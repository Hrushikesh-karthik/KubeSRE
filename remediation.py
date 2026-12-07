"""
KubeSRE safe remediation module.

Allowed operations (all require human approval):
  - ImagePullBackOff  : patch_deployment_image to a known-good image
  - CrashLoopBackOff  : image rollback or rolling restart
  - OOMKilled         : patch_deployment_memory_limit (increase only)
  - FailedScheduling  : delete_pending_pod (Pending pods only)

All mutations require human approval — via browser (dashboard) or terminal.
Every action is recorded in remediation_audit.jsonl.
"""

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

AUDIT_FILE = Path("remediation_audit.jsonl")

ALLOWED_TOOLS = {
    "patch_deployment_image",
    "patch_deployment_memory_limit",
    "patch_deployment_restart",
    "delete_pending_pod",
    "verify_deployment",
    "get_deployment",
    "get_deployment_replicasets",
    "get_pod_resource_requests",
    "get_node_resources",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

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


def audit(action, data):
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "action": action, **data}
    with AUDIT_FILE.open("a") as f:
        f.write(json.dumps(record, default=str) + "\n")


async def call(client, tool, arguments):
    if tool not in ALLOWED_TOOLS:
        audit("TOOL_BLOCKED", {"tool": tool, "arguments": arguments})
        raise PermissionError(f"Tool '{tool}' is not in the remediation allowlist.")
    result = await client.call_tool(tool, arguments)
    return extract_result(result)


def ask_approval(proposal_lines, approval_phrase, inv=None):
    """
    Wait for human approval.
    - If inv is provided: waits for a browser decision via dashboard_state.
    - Otherwise: terminal input fallback.
    """
    print()
    for line in proposal_lines:
        print(line)

    if inv is not None:
        import dashboard_state as ds
        ds.update(inv, approval_phrase=approval_phrase, status="awaiting_approval")
        print(f"Waiting for browser approval at http://localhost:5001 ...")
        for _ in range(360):
            decision = ds.consume_approval(approval_phrase)
            if decision == "approved":
                print("Browser: APPROVED")
                return True
            if decision == "rejected":
                print("Browser: REJECTED")
                return False
            time.sleep(0.5)
        print("Approval timeout — no decision within 3 minutes.")
        return False

    print(f"\nTo approve, type this exact phrase:\n  {approval_phrase}")
    response = input("\nYour approval: ").strip()
    return response == approval_phrase


async def wait_for_healthy(client, deployment_name, namespace, attempts=24, interval=5):
    verification = {}
    for attempt in range(attempts):
        verification = await call(client, "verify_deployment",
            {"deployment_name": deployment_name, "namespace": namespace})
        if verification.get("healthy"):
            return verification
        print(f"  Waiting for recovery... attempt {attempt + 1}/{attempts}")
        await asyncio.sleep(interval)
    return verification


def _update_inv(inv, **kwargs):
    if inv is not None:
        import dashboard_state as ds
        ds.update(inv, **kwargs)


def _report_verification(verification, deployment_name, inv=None):
    if verification.get("healthy"):
        print(f"\n  SUCCESS: {deployment_name} is healthy.")
        print(json.dumps(verification, indent=2))
        audit("REMEDIATION_VERIFIED", verification)
        _update_inv(inv, status="verified", verification=verification)
    else:
        print(f"\n  WARNING: {deployment_name} not healthy within timeout.")
        print(json.dumps(verification, indent=2))
        audit("REMEDIATION_VERIFICATION_FAILED", verification)
        _update_inv(inv, status="failed", verification=verification)


# ---------------------------------------------------------------------------
# Per-incident handlers
# ---------------------------------------------------------------------------

async def _remediate_imagepull(client, namespace, pod, inv=None):
    deployment_name = pod.get("deployment") or _infer_deployment(pod)
    container_name = pod.get("container")

    deployment  = await call(client, "get_deployment", {"deployment_name": deployment_name, "namespace": namespace})
    replica_sets = await call(client, "get_deployment_replicasets", {"deployment_name": deployment_name, "namespace": namespace})

    current_container = next(
        (c for c in deployment["containers"] if container_name is None or c["name"] == container_name), None)
    if not current_container:
        audit("REMEDIATION_BLOCKED", {"reason": "Container not found", "deployment": deployment_name})
        _update_inv(inv, status="blocked")
        return

    current_image = current_container["image"]
    cname = current_container["name"]
    known_good = {c["image"] for rs in replica_sets if rs["ready_replicas"] > 0
                  for c in rs["containers"] if c["name"] == cname}
    known_good.discard(current_image)

    if len(known_good) != 1:
        audit("REMEDIATION_BLOCKED", {"reason": "Ambiguous known-good image",
              "current_image": current_image, "candidates": list(known_good)})
        _update_inv(inv, status="blocked")
        return

    await _rollback_image(client, namespace, deployment_name, cname,
                          current_image, next(iter(known_good)), "ImagePullBackOff", inv=inv)


async def _remediate_crashloop(client, namespace, pod, inv=None):
    deployment_name = pod.get("deployment") or _infer_deployment(pod)
    if not deployment_name:
        audit("REMEDIATION_BLOCKED", {"reason": "Cannot infer deployment", "pod": pod.get("name")})
        _update_inv(inv, status="blocked")
        return

    container_name = pod.get("container")
    try:
        deployment  = await call(client, "get_deployment", {"deployment_name": deployment_name, "namespace": namespace})
        replica_sets = await call(client, "get_deployment_replicasets", {"deployment_name": deployment_name, "namespace": namespace})
        current_container = next(
            (c for c in deployment["containers"] if container_name is None or c["name"] == container_name), None)
        if current_container:
            current_image = current_container["image"]
            cname = current_container["name"]
            known_good = {c["image"] for rs in replica_sets if rs["ready_replicas"] > 0
                          for c in rs["containers"] if c["name"] == cname}
            known_good.discard(current_image)
            if len(known_good) == 1:
                return await _rollback_image(client, namespace, deployment_name, cname,
                                             current_image, next(iter(known_good)), "CrashLoopBackOff", inv=inv)
    except Exception as e:
        print(f"  Rollback check failed ({e}). Falling back to restart.")

    approval_phrase = f"APPROVE RESTART {namespace}/{deployment_name}"
    proposal = {"action": "Rolling restart", "deployment": deployment_name,
                "note": "No known-good image found. Restart only."}
    _update_inv(inv, proposal=proposal, approval_phrase=approval_phrase, status="awaiting_approval")

    audit("REMEDIATION_PROPOSED", {"incident": "CrashLoopBackOff", "namespace": namespace,
          "deployment": deployment_name, "action": "rolling_restart"})

    approved = ask_approval([
        "--- REMEDIATION PROPOSAL: CrashLoopBackOff ---",
        f"  Deployment : {deployment_name}",
        f"  Action     : Rolling restart (no known-good image in history)",
    ], approval_phrase, inv=inv)

    if not approved:
        audit("REMEDIATION_REJECTED", {"deployment": deployment_name})
        _update_inv(inv, status="rejected")
        return

    audit("REMEDIATION_APPROVED", {"deployment": deployment_name})
    result = await call(client, "patch_deployment_restart",
        {"deployment_name": deployment_name, "approval_phrase": approval_phrase, "namespace": namespace})
    audit("REMEDIATION_EXECUTED", result)
    _update_inv(inv, status="executed", result=result)
    verification = await wait_for_healthy(client, deployment_name, namespace)
    _report_verification(verification, deployment_name, inv=inv)


async def _rollback_image(client, namespace, deployment_name, container_name,
                          current_image, target_image, incident, inv=None):
    approval_phrase = f"APPROVE {namespace}/{deployment_name} {container_name}: {current_image} -> {target_image}"
    proposal = {"action": "Image rollback", "deployment": deployment_name,
                "container": container_name, "from": current_image, "to": target_image,
                "evidence": "Target image is used by a healthy ReplicaSet."}

    audit("REMEDIATION_PROPOSED", {"incident": incident, "namespace": namespace,
          "deployment": deployment_name, "container": container_name,
          "current_image": current_image, "target_image": target_image})
    _update_inv(inv, proposal=proposal, approval_phrase=approval_phrase, status="awaiting_approval")

    approved = ask_approval([
        f"--- REMEDIATION PROPOSAL: {incident} ---",
        f"  Deployment : {deployment_name}  Container: {container_name}",
        f"  Action     : Roll image back",
        f"  From       : {current_image}",
        f"  To         : {target_image}",
        "  Evidence   : Target image used by a healthy ReplicaSet.",
    ], approval_phrase, inv=inv)

    if not approved:
        audit("REMEDIATION_REJECTED", {"deployment": deployment_name,
              "current_image": current_image, "target_image": target_image})
        _update_inv(inv, status="rejected")
        return

    audit("REMEDIATION_APPROVED", {"deployment": deployment_name,
          "current_image": current_image, "target_image": target_image})
    result = await call(client, "patch_deployment_image", {
        "deployment_name": deployment_name, "container_name": container_name,
        "expected_current_image": current_image, "target_image": target_image,
        "approval_phrase": approval_phrase, "namespace": namespace})
    audit("REMEDIATION_EXECUTED", result)
    _update_inv(inv, status="executed", result=result)
    verification = await wait_for_healthy(client, deployment_name, namespace)
    _report_verification(verification, deployment_name, inv=inv)


async def _remediate_oomkilled(client, namespace, pod, inv=None):
    deployment_name = pod.get("deployment") or _infer_deployment(pod)
    if not deployment_name:
        audit("REMEDIATION_BLOCKED", {"reason": "Cannot infer deployment", "pod": pod.get("name")})
        _update_inv(inv, status="blocked")
        return

    oom_container = next((c for c in pod.get("containers", []) if c.get("state") == "OOMKilled"), None)
    if not oom_container:
        containers = pod.get("containers", [])
        oom_container = containers[0] if containers else None
    if not oom_container:
        audit("REMEDIATION_BLOCKED", {"reason": "No container identified", "pod": pod.get("name")})
        _update_inv(inv, status="blocked")
        return

    container_name = oom_container["name"]
    resource_info = await call(client, "get_pod_resource_requests",
        {"pod_name": pod["name"], "namespace": namespace})
    container_resources = next((r for r in (resource_info or []) if r["container"] == container_name), {})
    current_limit = container_resources.get("limits_memory", "not set")
    new_limit = _double_memory(current_limit)

    if new_limit is None:
        audit("REMEDIATION_BLOCKED", {"reason": f"Unparseable memory limit: {current_limit}", "pod": pod.get("name")})
        _update_inv(inv, status="blocked")
        return

    approval_phrase = f"APPROVE MEMORY {namespace}/{deployment_name} {container_name}: limit={new_limit}"
    proposal = {"action": "Increase memory limit", "deployment": deployment_name,
                "container": container_name, "current_limit": current_limit,
                "new_limit": new_limit, "reason": "Container killed by OOM killer. Proposing 2× increase."}

    audit("REMEDIATION_PROPOSED", {"incident": "OOMKilled", "namespace": namespace,
          "deployment": deployment_name, "container": container_name,
          "current_memory_limit": current_limit, "proposed_memory_limit": new_limit})
    _update_inv(inv, proposal=proposal, approval_phrase=approval_phrase, status="awaiting_approval")

    approved = ask_approval([
        "--- REMEDIATION PROPOSAL: OOMKilled ---",
        f"  Deployment     : {deployment_name}  Container: {container_name}",
        f"  Current limit  : {current_limit}",
        f"  Proposed limit : {new_limit}  (2x increase)",
        "  Action         : Increase memory limit",
    ], approval_phrase, inv=inv)

    if not approved:
        audit("REMEDIATION_REJECTED", {"deployment": deployment_name,
              "container": container_name, "proposed_memory_limit": new_limit})
        _update_inv(inv, status="rejected")
        return

    audit("REMEDIATION_APPROVED", {"deployment": deployment_name,
          "container": container_name, "new_memory_limit": new_limit})
    result = await call(client, "patch_deployment_memory_limit", {
        "deployment_name": deployment_name, "container_name": container_name,
        "new_memory_limit": new_limit, "approval_phrase": approval_phrase, "namespace": namespace})
    audit("REMEDIATION_EXECUTED", result)
    _update_inv(inv, status="executed", result=result)
    verification = await wait_for_healthy(client, deployment_name, namespace)
    _report_verification(verification, deployment_name, inv=inv)


async def _remediate_failedscheduling(client, namespace, pod, inv=None):
    pod_name = pod["name"]
    deployment_name = pod.get("deployment") or _infer_deployment(pod)

    node_resources = await call(client, "get_node_resources", {"namespace": namespace})
    resource_info  = await call(client, "get_pod_resource_requests",
        {"pod_name": pod_name, "namespace": namespace})

    proposal = {"action": "BLOCKED — human decision required",
                "reason": "Reducing resource requests requires knowing the application's actual needs.",
                "node_resources": node_resources, "pod_requests": resource_info,
                "instruction": "Edit the Deployment manifest to lower requests, then re-apply."}

    audit("REMEDIATION_BLOCKED", {"incident": "FailedScheduling",
          "reason": "Automatic reduction of resource requests is blocked.",
          "pod": pod_name, "deployment": deployment_name,
          "node_resources": node_resources, "pod_resource_requests": resource_info})

    approval_phrase = f"APPROVE DELETE POD {namespace}/{pod_name}"
    _update_inv(inv, proposal={**proposal,
        "action": "Delete stuck Pending pod (optional — only after fixing manifest)",
        "approval_phrase": approval_phrase},
        approval_phrase=approval_phrase, status="awaiting_approval")

    approved = ask_approval([
        "--- FailedScheduling: AUTOMATIC FIX BLOCKED ---",
        "  Reason: Reducing resource requests is a human decision.",
        "  Action: Edit the Deployment manifest, then optionally delete the stuck pod.",
        f"  Pod: {pod_name}",
    ], approval_phrase, inv=inv)

    if approved:
        audit("REMEDIATION_APPROVED", {"incident": "FailedScheduling",
              "action": "delete_pending_pod", "pod": pod_name})
        result = await call(client, "delete_pending_pod",
            {"pod_name": pod_name, "approval_phrase": approval_phrase, "namespace": namespace})
        audit("REMEDIATION_EXECUTED", result)
        _update_inv(inv, status="executed", result=result)
    else:
        print("  Pending pod left in place.")
        _update_inv(inv, status="rejected")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def remediate_if_approved(client, diagnosis, pod=None, inv=None):
    if pod is None:
        pod = {}

    print("\n========== REMEDIATION PLANNER ==========")

    if not diagnosis.get("accepted"):
        print("Diagnosis uncertain — blocked.")
        audit("REMEDIATION_BLOCKED", {"reason": "Uncertain SIE classification",
              "candidate": diagnosis.get("candidate"), "similarity": diagnosis.get("similarity")})
        _update_inv(inv, status="blocked")
        return

    handlers = {
        "ImagePullBackOff": _remediate_imagepull,
        "CrashLoopBackOff": _remediate_crashloop,
        "OOMKilled":        _remediate_oomkilled,
        "FailedScheduling": _remediate_failedscheduling,
    }

    incident = diagnosis.get("incident")
    handler  = handlers.get(incident)

    if handler is None:
        print(f"No handler for: {incident}")
        audit("REMEDIATION_BLOCKED", {"reason": f"No handler for: {incident}", "pod": pod.get("name")})
        _update_inv(inv, status="blocked")
        return

    print(f"Incident: {incident}  Pod: {pod.get('name', '?')}")
    await handler(client, "sre-lab", pod, inv=inv)


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _infer_deployment(pod):
    name = pod.get("name", "")
    parts = name.rsplit("-", 2)
    return parts[0] if len(parts) == 3 else None


def _double_memory(value):
    if not value or value == "not set":
        return "256Mi"
    value = str(value)
    try:
        if value.endswith("Gi"):
            return f"{int(float(value[:-2]) * 2)}Gi"
        if value.endswith("Mi"):
            return f"{int(float(value[:-2]) * 2)}Mi"
        if value.endswith("Ki"):
            return f"{int(float(value[:-2]) / 1024 * 2)}Mi"
    except ValueError:
        return None
    return None
