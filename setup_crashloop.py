"""
Sets up the CrashLoopBackOff demo directly via the Kubernetes Python client.
No PowerShell JSON escaping issues.

Step 1: Deploy busybox:1.35 with sleep 3600  → healthy ReplicaSet
Step 2: Patch to busybox:1.36 with exit 1   → CrashLoopBackOff
"""
import time
from kubernetes import client, config

config.load_kube_config()
apps = client.AppsV1Api()

NAMESPACE = "sre-lab"
NAME = "crashloop-demo"

# Step 1: healthy deployment
healthy = {
    "apiVersion": "apps/v1",
    "kind": "Deployment",
    "metadata": {"name": NAME, "namespace": NAMESPACE},
    "spec": {
        "replicas": 1,
        "selector": {"matchLabels": {"app": NAME}},
        "template": {
            "metadata": {"labels": {"app": NAME}},
            "spec": {
                "containers": [{
                    "name": "app",
                    "image": "busybox:1.35",
                    "command": ["/bin/sh", "-c", "echo 'App OK'; sleep 3600"]
                }]
            }
        }
    }
}

print("Step 1: creating healthy deployment (busybox:1.35, sleep 3600)...")
try:
    apps.delete_namespaced_deployment(NAME, NAMESPACE)
    time.sleep(3)
except Exception:
    pass

apps.create_namespaced_deployment(NAMESPACE, healthy)

# Wait for it to become ready
print("Waiting for healthy rollout...", end="", flush=True)
for _ in range(30):
    d = apps.read_namespaced_deployment(NAME, NAMESPACE)
    if (d.status.ready_replicas or 0) >= 1:
        print(" ready.")
        break
    print(".", end="", flush=True)
    time.sleep(2)

# Step 2: patch to crashing image + command
print("Step 2: patching to busybox:1.36 with 'exit 1' command...")
patch = {
    "spec": {
        "template": {
            "spec": {
                "containers": [{
                    "name": "app",
                    "image": "busybox:1.36",
                    "command": ["/bin/sh", "-c", "echo 'SIMULATED CRASH'; exit 1"]
                }]
            }
        }
    }
}
apps.patch_namespaced_deployment(NAME, NAMESPACE, patch)

print("Waiting 30s for CrashLoopBackOff to appear...")
time.sleep(30)

# Show current state
v1 = client.CoreV1Api()
pods = v1.list_namespaced_pod(NAMESPACE, label_selector="app=crashloop-demo")
for pod in pods.items:
    for cs in (pod.status.container_statuses or []):
        state = "Running"
        if cs.state.waiting:
            state = cs.state.waiting.reason
        elif cs.state.terminated:
            state = cs.state.terminated.reason
        print(f"  Pod: {pod.metadata.name}  state={state}  restarts={cs.restart_count}")

print("\nDone. Now run: python main.py")
print("Approve with: APPROVE sre-lab/crashloop-demo app: busybox:1.36 -> busybox:1.35")
