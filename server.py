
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

            # last_state captures what the container did before the
            # current state — critical for OOMKilled, which shows as
            # CrashLoopBackOff in the current state.
            last_state = status.last_state
            last_terminated_reason = None
            last_terminated_exit_code = None
            if last_state and last_state.terminated:
                last_terminated_reason = last_state.terminated.reason
                last_terminated_exit_code = last_state.terminated.exit_code

            containers.append({
                "name": status.name,
                "state": container_state,
                "message": message,
                "restarts": status.restart_count,
                "last_terminated_reason": last_terminated_reason,
                "last_terminated_exit_code": last_terminated_exit_code,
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
        # Skip pods that are terminating — they are being replaced,
        # not part of the healthy desired count.
        if pod.metadata.deletion_timestamp is not None:
            continue
        pod_results.append({
            "name": pod.metadata.name,
            "phase": pod.status.phase,
            "ready": all(
                c.ready
                for c in (pod.status.container_statuses or [])
            ) and bool(pod.status.container_statuses)
        })

    ready = sum(1 for p in pod_results if p["ready"])

    # Base health on actual pod readiness (terminating pods already excluded)
    # rather than deployment status counters, which lag during rollouts and
    # count terminating pods as unavailable even after the new pod is ready.
    healthy = ready >= desired and desired > 0

    return {
        "healthy": healthy,
        "desired_replicas": desired,
        "updated_replicas": status.updated_replicas or 0,
        "available_replicas": status.available_replicas or 0,
        "ready_pods": ready,
        "pods": pod_results
    }


@mcp.tool()
def get_node_resources(namespace: str = "sre-lab"):
    """List nodes with their allocatable CPU and memory, and current pod counts."""
    nodes = v1.list_node()
    results = []
    for node in nodes.items:
        allocatable = node.status.allocatable or {}
        conditions = {
            c.type: c.status
            for c in (node.status.conditions or [])
        }
        results.append({
            "name": node.metadata.name,
            "allocatable_cpu": allocatable.get("cpu", "unknown"),
            "allocatable_memory": allocatable.get("memory", "unknown"),
            "ready": conditions.get("Ready", "Unknown"),
            "labels": node.metadata.labels or {},
        })
    return results


@mcp.tool()
def get_pod_resource_requests(pod_name: str, namespace: str = "sre-lab"):
    """Get CPU and memory requests and limits for all containers in a pod."""
    pod = v1.read_namespaced_pod(name=pod_name, namespace=namespace)
    result = []
    for container in (pod.spec.containers or []):
        resources = container.resources or {}
        requests = (resources.requests or {}) if resources else {}
        limits = (resources.limits or {}) if resources else {}
        result.append({
            "container": container.name,
            "requests_cpu": requests.get("cpu"),
            "requests_memory": requests.get("memory"),
            "limits_cpu": limits.get("cpu"),
            "limits_memory": limits.get("memory"),
        })
    return result


@mcp.tool()
def patch_deployment_memory_limit(
    deployment_name: str,
    container_name: str,
    new_memory_limit: str,
    approval_phrase: str,
    namespace: str = "sre-lab",
):
    """
    Increase a Deployment container's memory limit.

    Requires exact human approval phrase and an increase (not a decrease).
    Only valid memory suffixes accepted: Mi, Gi.
    """
    check_namespace(namespace)

    expected_phrase = (
        f"APPROVE MEMORY {namespace}/{deployment_name} "
        f"{container_name}: limit={new_memory_limit}"
    )
    if approval_phrase != expected_phrase:
        raise ValueError("Approval validation failed.")

    # Validate suffix
    if not any(new_memory_limit.endswith(suffix) for suffix in ("Mi", "Gi")):
        raise ValueError(
            "Memory limit must use Mi or Gi suffix (e.g. 256Mi, 1Gi)."
        )

    deployment = apps.read_namespaced_deployment(
        name=deployment_name, namespace=namespace
    )
    containers = deployment.spec.template.spec.containers
    target = next((c for c in containers if c.name == container_name), None)
    if not target:
        raise ValueError(f"Container '{container_name}' not found.")

    # Enforce increase-only
    current_limit = None
    if target.resources and target.resources.limits:
        current_limit = target.resources.limits.get("memory")

    def to_mib(val):
        if val is None:
            return 0
        val = str(val)
        if val.endswith("Gi"):
            return float(val[:-2]) * 1024
        if val.endswith("Mi"):
            return float(val[:-2])
        if val.endswith("Ki"):
            return float(val[:-2]) / 1024
        return float(val) / (1024 * 1024)

    if current_limit and to_mib(new_memory_limit) <= to_mib(current_limit):
        raise ValueError(
            f"New limit ({new_memory_limit}) must be greater than "
            f"current limit ({current_limit}). Decreases are blocked."
        )

    patch = {
        "spec": {
            "template": {
                "spec": {
                    "containers": [{
                        "name": container_name,
                        "resources": {
                            "limits": {"memory": new_memory_limit}
                        }
                    }]
                }
            }
        }
    }
    result = apps.patch_namespaced_deployment(
        name=deployment_name, namespace=namespace, body=patch
    )
    return {
        "success": True,
        "deployment": result.metadata.name,
        "container": container_name,
        "old_memory_limit": current_limit,
        "new_memory_limit": new_memory_limit,
        "generation": result.metadata.generation,
    }


@mcp.tool()
def delete_pending_pod(
    pod_name: str,
    approval_phrase: str,
    namespace: str = "sre-lab",
):
    """
    Delete a Pending pod so Kubernetes reschedules it after the root cause is fixed.

    Only deletes Pending pods. Requires exact human approval phrase.
    """
    check_namespace(namespace)

    expected_phrase = f"APPROVE DELETE POD {namespace}/{pod_name}"
    if approval_phrase != expected_phrase:
        raise ValueError("Approval validation failed.")

    pod = v1.read_namespaced_pod(name=pod_name, namespace=namespace)
    if pod.status.phase not in ("Pending", None):
        raise ValueError(
            f"Pod '{pod_name}' is not Pending (phase={pod.status.phase}). "
            "Deletion of non-Pending pods is blocked."
        )

    v1.delete_namespaced_pod(name=pod_name, namespace=namespace)
    return {
        "success": True,
        "deleted_pod": pod_name,
        "namespace": namespace,
        "note": "Pod deleted. If the root cause is fixed the ReplicaSet will reschedule it.",
    }


@mcp.tool()
def patch_deployment_restart(
    deployment_name: str,
    approval_phrase: str,
    namespace: str = "sre-lab",
):
    """
    Trigger a rolling restart of a Deployment by patching its restart annotation.

    Used to recover CrashLoopBackOff after a config fix.
    Requires exact human approval phrase.
    """
    check_namespace(namespace)

    expected_phrase = (
        f"APPROVE RESTART {namespace}/{deployment_name}"
    )
    if approval_phrase != expected_phrase:
        raise ValueError("Approval validation failed.")

    import datetime
    patch = {
        "spec": {
            "template": {
                "metadata": {
                    "annotations": {
                        "kubectl.kubernetes.io/restartedAt":
                            datetime.datetime.utcnow().isoformat() + "Z"
                    }
                }
            }
        }
    }
    result = apps.patch_namespaced_deployment(
        name=deployment_name, namespace=namespace, body=patch
    )
    return {
        "success": True,
        "deployment": result.metadata.name,
        "generation": result.metadata.generation,
        "note": "Rolling restart triggered.",
    }


if __name__ == "__main__":
    mcp.run()
