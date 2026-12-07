# Runbook: FailedScheduling

## Summary
Kubernetes cannot place a pod onto any node. The pod stays in Pending state
indefinitely. The scheduler has evaluated every node and found none that
satisfies the pod's requirements.

## Symptoms
- `kubectl get pods` shows STATUS = Pending with no change over time
- `kubectl describe pod <name>` shows FailedScheduling events
- Event message: "0/N nodes are available: N Insufficient memory" (or cpu, or taint)

## Common causes

### 1. Insufficient CPU or memory
The pod requests more CPU or memory than any node can provide.
```
kubectl describe nodes | grep -A5 "Allocated resources"
kubectl get pod <pod> -o json | jq '.spec.containers[].resources.requests'
```

### 2. Node taint not tolerated
Nodes have taints (e.g. `node-role.kubernetes.io/control-plane`) that the
pod does not tolerate. Add a matching toleration to the pod spec or use a
worker node.

### 3. Node affinity / nodeSelector mismatch
The pod has a `nodeSelector` or `nodeAffinity` rule that no node satisfies.
Check labels on nodes: `kubectl get nodes --show-labels`

### 4. PersistentVolumeClaim not bound or zone mismatch
If the pod uses a PVC in a specific availability zone and no node exists in
that zone, it will not schedule.

### 5. Too many pods for the available nodes (DaemonSet anti-affinity)
Pod anti-affinity rules prevent more than one replica per node when fewer
nodes are available than replicas.

## Diagnostic steps
1. `kubectl describe pod <pod>` — read the full FailedScheduling message
2. `kubectl describe nodes` — check Allocatable vs Allocated for each node
3. `kubectl get events -n <namespace> --field-selector reason=FailedScheduling`
4. Compare pod resource requests against node allocatable capacity

## Remediation options
- **Reduce resource requests** in the Deployment manifest to realistic values
- **Add nodes** to the cluster (scale node group or add a worker)
- **Remove or fix taints/tolerations** if the cause is a taint
- **Fix nodeSelector/affinity** rules to match available nodes

After fixing the manifest:
```
kubectl apply -f deployment.yaml
kubectl delete pod <stuck-pending-pod>   # optional: force immediate reschedule
```

## Escalation
If no node has capacity and adding nodes is not possible, escalate to
platform/infrastructure team to provision additional capacity.
