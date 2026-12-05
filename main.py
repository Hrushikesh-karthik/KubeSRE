from pathlib import Path
import asyncio
import json

from fastmcp import Client
from incident_classifier import classify_incident
from remediation import remediate_if_approved

NAMESPACE = "sre-lab"


def extract_result(result):
    """Extract data from a FastMCP tool result."""

    if getattr(result, "is_error", False):
        raise RuntimeError(str(result.content))

    data = getattr(result, "structured_content", None)

    if data is not None:
        if isinstance(data, dict) and "result" in data:
            return data["result"]
        return data

    for item in getattr(result, "content", []):
        if hasattr(item, "text"):
            try:
                return json.loads(item.text)
            except json.JSONDecodeError:
                return item.text

    return None


def build_evidence(pod, details, events):
    """Build incident evidence from Kubernetes data."""

    evidence = [
        f"Pod name: {pod['name']}",
        f"Namespace: {NAMESPACE}",
        f"Pod phase: {pod.get('phase')}",
    ]

    for container in pod.get("containers", []):
        evidence.extend(
            [
                f"Container: {container['name']}",
                f"Container state: {container['state']}",
                f"Container message: {container.get('message')}",
                f"Restart count: {container['restarts']}",
            ]
        )

    evidence.extend(
        [
            f"Pod reason: {details.get('reason')}",
            f"Pod message: {details.get('message')}",
        ]
    )

    for event in events:
        evidence.extend(
            [
                f"Event type: {event.get('type')}",
                f"Event reason: {event.get('reason')}",
                f"Event message: {event.get('message')}",
            ]
        )

    return "\n".join(
        str(value) for value in evidence if value is not None
    )


async def investigate():
    async with Client(Path("server.py")) as client:

        print("\n================================")
        print(" KUBESRE AGENT")
        print("================================")

        print("\nConnecting to Kubernetes MCP...")

        tools = await client.list_tools()
        available = {tool.name for tool in tools}

        required = {
            "get_pods",
            "describe_pod",
            "get_pod_events",
            "get_pod_logs",
            "get_deployment",
            "get_deployment_replicasets",
            "patch_deployment_image",
            "verify_deployment",
        }

        missing = required - available

        if missing:
            raise RuntimeError(
                f"Missing MCP tools: {missing}"
            )

        print("MCP connection successful!")

        print("\nScanning Kubernetes namespace:", NAMESPACE)

        result = await client.call_tool(
            "get_pods",
            {"namespace": NAMESPACE},
        )

        pods = extract_result(result)

        if not pods:
            print("No pods found.")
            return

        unhealthy_count = 0

        for pod in pods:

            containers = pod.get("containers", [])

            unhealthy = (
                pod.get("phase") != "Running"
                or any(
                    container.get("state") != "Running"
                    for container in containers
                )
            )

            if not unhealthy:
                continue

            unhealthy_count += 1

            print("\n--------------------------------")
            print("Investigating:", pod["name"])
            print("--------------------------------")

            details_result = await client.call_tool(
                "describe_pod",
                {
                    "pod_name": pod["name"],
                    "namespace": NAMESPACE,
                },
            )

            details = extract_result(details_result)

            events_result = await client.call_tool(
                "get_pod_events",
                {
                    "pod_name": pod["name"],
                    "namespace": NAMESPACE,
                },
            )

            events = extract_result(events_result)

            logs_result = await client.call_tool(
                "get_pod_logs",
                {
                    "pod_name": pod["name"],
                    "namespace": NAMESPACE,
                    "previous": True,
                },
            )

            logs = extract_result(logs_result)

            if isinstance(logs, str):
                log_text = logs
            else:
                log_text = json.dumps(
                    logs,
                    default=str,
                    indent=2
                )

            evidence = build_evidence(
                pod,
                details or {},
                events or [],
            )

            if log_text:
                evidence += (
                    f"\nPrevious container logs:\n{log_text}"
                )

            print("\nCollected Kubernetes Evidence:")
            print(evidence)

            print("\nSending evidence to Superlinked SIE...")

            diagnosis = classify_incident(evidence)

            print("\n========== DIAGNOSIS ==========")
            print(
                "Detected incident:",
                diagnosis["incident"]
            )
            print(
                "Candidate:",
                diagnosis["candidate"]
            )
            print(
                "Similarity:",
                diagnosis["similarity"]
            )

            print("\nRankings:")

            for item in diagnosis["rankings"]:
                print(
                    item["incident"],
                    ":",
                    item["similarity"],
                )

            if not diagnosis["accepted"]:
                print("\nWARNING: Diagnosis uncertain.")
                print(
                    "Human investigation required."
                )
                print(
                    "Automatic remediation will not proceed."
                )
            else:
                print(
                    "\nEvidence-backed candidate diagnosis generated."
                )

            print("\n================================")

            await remediate_if_approved(
                client,
                diagnosis,
            )

        if unhealthy_count == 0:
            print("\nAll observed pods are healthy!")

        print("\nInvestigation completed.")


if __name__ == "__main__":
    asyncio.run(investigate())
