from kubernetes import client, config

config.load_kube_config()

v1 = client.CoreV1Api()

print("Connected to Kubernetes!")

nodes = v1.list_node()

for node in nodes.items:
    print("Node:", node.metadata.name)

pods = v1.list_namespaced_pod(
    namespace="sre-lab"
)

for pod in pods.items:
    print("Pod:", pod.metadata.name)
    print("Status:", pod.status.phase)
