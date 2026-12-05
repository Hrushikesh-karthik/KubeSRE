
from fastmcp import FastMCP
from kubernetes import client, config

config.load_kube_config()

v1 = client.CoreV1Api()
apps = client.AppsV1Api()

mcp = FastMCP("KubeSRE-Agent")

ALLOWED_NAMESPACE = "sre-lab"


def check_namespace(namespace):
    if namespace != ALLOWED_NAMESPACE:
        raise ValueError("Namespace is not authorized for remediation.")


@mcp.tool()
def get_pods(namespace: str = "sre-lab"):
    """Get pod names, phases, container states and restart counts."""

    pods = v1.list_namespaced_pod(namespace)
    results = []

    for pod in pods.items:
        containers = []

        for status in (pod.status.container_statuses or []):
            state = status.state

            if state.waiting:
                container_state = state.waiting.reason
                message = state.waiting.message
            elif state.terminated:
                container_state = state.terminated.reason
                message = state.terminated.message
            elif state.running:
                container_state = "Running"
                message = None
            else:
                container_state = "Unknown"
                message = None

            containers.append({
                "name": status.name,
                "state": container_state,
                "message": message,
                "restarts": status.restart_count
            })

        results.append({
            "name": pod.metadata.name,
            "phase": pod.status.phase,
            "node": pod.spec.node_name,
            "containers": containers
        })

    return results


@mcp.tool()
def get_pod_logs(
    pod_name: str,
    namespace: str = "sre-lab",
    previous: bool = False,
    container_name: str = None
):
    """Retrieve the last 100 lines of current or previous container logs."""
    try:
        return v1.read_namespaced_pod_log(
            name=pod_name,
            namespace=namespace,
            tail_lines=100,
            previous=previous,
            container=container_name
        )
    except Exception as e:
        return f"Unable to retrieve pod logs: {str(e)}"


@mcp.tool()
def describe_pod(pod_name: str, namespace: str = "sre-lab"):
    """Get detailed pod configuration and status."""

    pod = v1.read_namespaced_pod(
        name=pod_name,
        namespace=namespace
    )

    return {
        "name": pod.metadata.name,
        "phase": pod.status.phase,
        "node": pod.spec.node_name,
        "reason": pod.status.reason,
        "message": pod.status.message,
        "conditions": [
            {
                "type": c.type,
                "status": c.status,
                "reason": c.reason,
                "message": c.message
            }
            for c in (pod.status.conditions or [])
        ]
    }


@mcp.tool()
def get_pod_events(pod_name: str, namespace: str = "sre-lab"):
    """Retrieve Kubernetes events associated with a pod."""

    events = v1.list_namespaced_event(
        namespace=namespace,
        field_selector=f"involvedObject.name={pod_name}"
    )

    return [
        {
            "type": event.type,
            "reason": event.reason,
            "message": event.message,
            "count": event.count,
            "last_timestamp": str(
                event.last_timestamp or event.event_time
            )
        }
        for event in events.items
    ]


@mcp.tool()
def get_deployment(
    deployment_name: str,
    namespace: str = "sre-lab"
):
    """Inspect Deployment configuration and rollout status."""

    deployment = apps.read_namespaced_deployment(
        name=deployment_name,
        namespace=namespace
    )

    return {
        "name": deployment.metadata.name,
        "namespace": namespace,
        "generation": deployment.metadata.generation,
        "revision": (
            deployment.metadata.annotations or {}
        ).get("deployment.kubernetes.io/revision"),
        "replicas": deployment.spec.replicas,
        "containers": [
            {
                "name": c.name,
                "image": c.image
            }
            for c in deployment.spec.template.spec.containers
        ],
        "selector": deployment.spec.selector.match_labels or {},
        "status": {
            "observed_generation": (
                deployment.status.observed_generation or 0
            ),
            "updated_replicas": (
                deployment.status.updated_replicas or 0
            ),
            "ready_replicas": (
                deployment.status.ready_replicas or 0
            ),
            "available_replicas": (
                deployment.status.available_replicas or 0
            ),
            "unavailable_replicas": (
                deployment.status.unavailable_replicas or 0
            )
        }
    }


@mcp.tool()
def get_deployment_replicasets(
    deployment_name: str,
    namespace: str = "sre-lab"
):
    """Inspect ReplicaSets belonging to a Deployment."""

    deployment = apps.read_namespaced_deployment(
        name=deployment_name,
        namespace=namespace
    )

    selector = deployment.spec.selector.match_labels or {}

    label_selector = ",".join(
        f"{key}={value}" for key, value in selector.items()
    )

    replica_sets = apps.list_namespaced_replica_set(
        namespace=namespace,
        label_selector=label_selector
    )

    results = []

    for rs in replica_sets.items:
        owners = rs.metadata.owner_references or []

        if not any(
            owner.uid == deployment.metadata.uid
            and owner.kind == "Deployment"
            for owner in owners
        ):
            continue

        results.append({
            "name": rs.metadata.name,
            "revision": (
                rs.metadata.annotations or {}
            ).get("deployment.kubernetes.io/revision"),
            "desired_replicas": rs.spec.replicas or 0,
            "ready_replicas": rs.status.ready_replicas or 0,
            "containers": [
                {
                    "name": c.name,
                    "image": c.image
                }
                for c in rs.spec.template.spec.containers
            ]
        })

    return results


@mcp.tool()
def patch_deployment_image(
    deployment_name: str,
    container_name: str,
    expected_current_image: str,
    target_image: str,
    approval_phrase: str,
    namespace: str = "sre-lab"
):
    """
    Change one Deployment container image.

    Requires exact human approval phrase, expected current image,
    and a target image already used by a healthy ReplicaSet.
    """

    check_namespace(namespace)

    expected_phrase = (
        f"APPROVE {namespace}/{deployment_name} "
        f"{container_name}: "
        f"{expected_current_image} -> {target_image}"
    )

    if approval_phrase != expected_phrase:
        raise ValueError("Approval validation failed.")

    deployment = apps.read_namespaced_deployment(
        name=deployment_name,
        namespace=namespace
    )

    matching = [
        c for c in deployment.spec.template.spec.containers
        if c.name == container_name
    ]

    if len(matching) != 1:
        raise ValueError("Container not found or ambiguous.")

    if matching[0].image != expected_current_image:
        raise ValueError(
            "Deployment changed since the remediation proposal. "
            "Re-investigation required."
        )

    replica_sets = get_deployment_replicasets(
        deployment_name,
        namespace
    )

    known_good = any(
        rs["ready_replicas"] > 0
        and any(
            c["name"] == container_name
            and c["image"] == target_image
            for c in rs["containers"]
        )
        for rs in replica_sets
    )

    if not known_good:
        raise ValueError(
            "Target image is not backed by a healthy ReplicaSet."
        )

    patch = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [{
                        "name": container_name,
                        "image": target_image
                    }]
                }
            }
        }
    }

    result = apps.patch_namespaced_deployment(
        name=deployment_name,
        namespace=namespace,
        body=patch
    )

    return {
        "success": True,
        "deployment": result.metadata.name,
        "container": container_name,
        "old_image": expected_current_image,
        "new_image": target_image,
        "generation": result.metadata.generation
    }


@mcp.tool()
def verify_deployment(
    deployment_name: str,
    namespace: str = "sre-lab"
):
    """Verify rollout completion and actual Pod health."""

    deployment = apps.read_namespaced_deployment(
        name=deployment_name,
        namespace=namespace
    )

    desired = deployment.spec.replicas or 0
    status = deployment.status

    selector = deployment.spec.selector.match_labels or {}

    pods = v1.list_namespaced_pod(
        namespace=namespace,
        label_selector=",".join(
            f"{k}={v}" for k, v in selector.items()
        )
    )

    pod_results = []

    for pod in pods.items:
        pod_results.append({
            "name": pod.metadata.name,
            "phase": pod.status.phase,
            "ready": all(
                c.ready
                for c in (pod.status.container_statuses or [])
            ) and bool(pod.status.container_statuses)
        })

    ready = sum(1 for p in pod_results if p["ready"])

    healthy = (
        (status.observed_generation or 0)
        >= deployment.metadata.generation
        and (status.updated_replicas or 0) == desired
        and (status.available_replicas or 0) >= desired
        and (status.unavailable_replicas or 0) == 0
        and ready >= desired
    )

    return {
        "healthy": healthy,
        "desired_replicas": desired,
        "updated_replicas": status.updated_replicas or 0,
        "available_replicas": status.available_replicas or 0,
        "ready_pods": ready,
        "pods": pod_results
    }


if __name__ == "__main__":
    mcp.run()
