"""
KubeSRE continuous watcher.

Polls sre-lab every 30 seconds. When a pod becomes unhealthy it
automatically runs the full investigation pipeline and writes
results to dashboard_state so the browser dashboard can display them.

Key design:
- Tracks by DEPLOYMENT, not pod name. Once a deployment is remediated,
  it is suppressed for 2 poll cycles so old terminating pods from previous
  ReplicaSets don't trigger re-investigation.
- A deployment is only investigated if it has NO healthy pod at all.

Run:
    python watch_loop.py
Then open the dashboard at http://localhost:5001 in a separate terminal.
"""

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from fastmcp import Client
from incident_classifier import classify_incident
from remediation import remediate_if_approved
from runbook_retriever import retrieve_runbook
from llm_reasoning import reason
import dashboard_state as ds_state

NAMESPACE     = "sre-lab"
POLL_INTERVAL = 30
SERVER        = Path("server.py")
# Suppress a deployment for this many seconds after remediation
SUPPRESS_SECS = POLL_INTERVAL * 3


def extract_result(result):
    if getattr(result, "is_error", False):
        raise RuntimeError(str(result.content))
    data = getattr(result, "structured_content", None)
    if data is not None:
        return data.get("result", data) if isinstance(data, dict) else data
    for item in getattr(result, "content", []):
        if hasattr(item, "text"):
            try:
                return json.loads(item.text)
            except json.JSONDecodeError:
                return item.text
    return None


def build_evidence(pod, details, events):
    lines = [
        f"Pod name: {pod['name']}",
        f"Namespace: {NAMESPACE}",
        f"Pod phase: {pod.get('phase')}",
    ]
    for c in pod.get("containers", []):
        lines += [
            f"Container: {c['name']}",
            f"Container state: {c['state']}",
            f"Container message: {c.get('message')}",
            f"Restart count: {c['restarts']}",
        ]
        if c.get("last_terminated_reason"):
            lines.append(f"Last termination reason: {c['last_terminated_reason']}")
        if c.get("last_terminated_exit_code") is not None:
            lines.append(f"Last termination exit code: {c['last_terminated_exit_code']}")
    lines += [
        f"Pod reason: {details.get('reason')}",
        f"Pod message: {details.get('message')}",
    ]
    for ev in events:
        lines += [
            f"Event type: {ev.get('type')}",
            f"Event reason: {ev.get('reason')}",
            f"Event message: {ev.get('message')}",
        ]
    return "\n".join(str(v) for v in lines if v is not None)


def infer_deployment(pod_name):
    parts = pod_name.rsplit("-", 2)
    return parts[0] if len(parts) == 3 else pod_name


def deployment_is_healthy(pods, deployment_name):
    """Return True if the deployment has at least one fully ready pod."""
    for pod in pods:
        if infer_deployment(pod["name"]) != deployment_name:
            continue
        if pod.get("phase") != "Running":
            continue
        containers = pod.get("containers", [])
        if containers and all(
            c.get("state") == "Running" and c.get("ready", False)
            for c in containers
        ):
            return True
    return False


def pick_representative_pod(pods, deployment_name):
    """
    Pick the most informative unhealthy pod for a deployment —
    the one with the most restarts.
    """
    candidates = [
        p for p in pods
        if infer_deployment(p["name"]) == deployment_name
        and _pod_is_unhealthy(p)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda p: sum(
        c.get("restarts", 0) for c in p.get("containers", [])
    ))


def _pod_is_unhealthy(pod):
    if pod.get("phase") not in ("Running", "Succeeded"):
        return True
    return any(
        c.get("state") not in ("Running", "Completed")
        for c in pod.get("containers", [])
    )


def ts():
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


async def investigate_pod(mcp_client, pod):
    deployment = infer_deployment(pod["name"])
    inv = ds_state.new_investigation(pod["name"], deployment)
    print(f"\n[{ts()}] Investigating {pod['name']} (id: {inv['id']})")

    details  = extract_result(await mcp_client.call_tool(
        "describe_pod", {"pod_name": pod["name"], "namespace": NAMESPACE})) or {}
    events   = extract_result(await mcp_client.call_tool(
        "get_pod_events", {"pod_name": pod["name"], "namespace": NAMESPACE})) or []
    logs     = extract_result(await mcp_client.call_tool(
        "get_pod_logs", {"pod_name": pod["name"], "namespace": NAMESPACE, "previous": True}))
    log_text = logs if isinstance(logs, str) else json.dumps(logs, default=str)

    evidence = build_evidence(pod, details, events)
    if log_text:
        evidence += f"\nPrevious container logs:\n{log_text}"
    ds_state.update(inv, evidence=evidence)

    # SIE classification
    diagnosis = classify_incident(evidence)
    ds_state.update(inv,
        incident=diagnosis["incident"],
        similarity=diagnosis["similarity"],
        accepted=diagnosis["accepted"],
        rankings=diagnosis["rankings"],
    )

    # SIE runbook retrieval
    runbook_hits = retrieve_runbook(evidence, top_k=2 if diagnosis["accepted"] else 1)
    ds_state.update(inv, runbook_hits=runbook_hits)

    # LLM reasoning
    try:
        llm_analysis = reason(evidence, diagnosis, runbook_hits)
    except Exception as e:
        llm_analysis = f"LLM unavailable: {e}"
    ds_state.update(inv, llm_reasoning=llm_analysis)

    print(f"[{ts()}] SIE: {diagnosis['incident']} ({diagnosis['similarity']}) | LLM done")

    # OOMKilled override
    pod_meta = dict(pod)
    pod_meta["deployment"] = deployment
    if pod.get("containers"):
        pod_meta["container"] = pod["containers"][0]["name"]

    last_reasons = [
        c.get("last_terminated_reason")
        for c in pod.get("containers", [])
        if c.get("last_terminated_reason")
    ]
    if "OOMKilled" in last_reasons and diagnosis.get("incident") != "OOMKilled":
        diagnosis = dict(diagnosis)
        diagnosis["incident"] = "OOMKilled"
        diagnosis["accepted"] = True
        ds_state.update(inv, incident="OOMKilled", accepted=True)

    ds_state.update(inv, status="awaiting_approval" if diagnosis["accepted"] else "blocked")
    await remediate_if_approved(mcp_client, diagnosis, pod=pod_meta, inv=inv)


async def watch():
    print("\n" + "=" * 60)
    print(" KubeSRE WATCHER — continuous mode")
    print(f" Namespace    : {NAMESPACE}")
    print(f" Poll interval: {POLL_INTERVAL}s")
    print(f" Dashboard    : http://localhost:5001")
    print("=" * 60)

    # deployment_name → timestamp when it was last investigated
    # Prevents re-investigation for SUPPRESS_SECS after a remediation attempt
    last_investigated: dict[str, float] = {}

    async with Client(SERVER) as mcp_client:
        print(f"\n[{ts()}] MCP connected. Watching for failures...\n")

        while True:
            try:
                pods = extract_result(await mcp_client.call_tool(
                    "get_pods", {"namespace": NAMESPACE})) or []

                # Find all unique deployments that have at least one unhealthy pod
                unhealthy_deployments = {
                    infer_deployment(p["name"])
                    for p in pods if _pod_is_unhealthy(p)
                }

                for deployment in unhealthy_deployments:

                    # Skip if deployment already has a healthy pod
                    # (old RS pods terminating during a rollout)
                    if deployment_is_healthy(pods, deployment):
                        # Reset suppression — it recovered
                        last_investigated.pop(deployment, None)
                        continue

                    # Skip if we investigated this deployment recently
                    last = last_investigated.get(deployment, 0)
                    if time.time() - last < SUPPRESS_SECS:
                        continue

                    # Pick the most informative pod to investigate
                    pod = pick_representative_pod(pods, deployment)
                    if pod is None:
                        continue

                    last_investigated[deployment] = time.time()

                    try:
                        await investigate_pod(mcp_client, pod)
                    except Exception as e:
                        print(f"[{ts()}] Error investigating {deployment}: {e}")

            except Exception as e:
                print(f"[{ts()}] Scan error: {e}")

            print(f"[{ts()}] Scan done. Next in {POLL_INTERVAL}s...")
            await asyncio.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    print("Loading runbook index (SIE embeddings)...")
    from runbook_retriever import INDEX
    print(f"Runbook index ready: {len(INDEX.chunks)} sections.\n")
    asyncio.run(watch())
