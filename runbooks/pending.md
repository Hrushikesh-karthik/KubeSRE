# Runbook: Pod Stuck Pending

## Summary
A pod has been in Pending state for longer than expected. This is a
broad category — the pod has been accepted by the API server but is
waiting for something before it can start running.

## Symptoms
- `kubectl get pods` shows STATUS = Pending for more than a few minutes
- No FailedScheduling events (if there were, see the FailedScheduling runbook)
- Pod may be ContainerCreating or Init:0/N

## Common causes

### 1. Slow image pull
Large images can take minutes to pull on the first use. Check:
```
kubectl describe pod <pod>   # look for "Pulling image" event
```

### 2. PersistentVolumeClaim not bound
The pod is waiting for a PVC to be provisioned and bound.
```
kubectl get pvc -n <namespace>
kubectl describe pvc <name>
```
Check StorageClass provisioner availability.

### 3. Init container running or failing
Init containers must complete before the main container starts.
```
kubectl logs <pod> -c <init-container-name>
```

### 4. Insufficient resources (see FailedScheduling runbook)
If `kubectl describe pod` shows FailedScheduling events, follow the
FailedScheduling runbook instead.

### 5. Namespace resource quota exceeded
```
kubectl describe resourcequota -n <namespace>
```

## Diagnostic steps
1. `kubectl describe pod <pod>` — read the Events section carefully
2. `kubectl get events -n <namespace>` — look for warnings
3. `kubectl get pvc -n <namespace>` — check PVC status
4. `kubectl logs <pod> -c <init-container>` — if init containers present

## Remediation
- Wait if the cause is a slow image pull (monitor with `kubectl describe pod`)
- Fix PVC provisioning if the StorageClass is misconfigured
- Fix init container errors if they are failing
- Delete and re-create the pod if it appears stuck with no clear cause

## Escalation
Pending pods that do not resolve within 10 minutes with no clear cause
should be escalated to the platform team.
