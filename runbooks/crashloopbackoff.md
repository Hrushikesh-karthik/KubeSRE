# Runbook: CrashLoopBackOff

## Summary
A container is repeatedly crashing and Kubernetes is restarting it with
exponential back-off (10s, 20s, 40s … up to 5 minutes between attempts).

## Symptoms
- `kubectl get pods` shows STATUS = CrashLoopBackOff
- Restart count increases over time
- `kubectl describe pod <name>` shows Back-off restarting failed container
- Exit code is non-zero (commonly 1, 2, or 127)

## Common causes

### 1. Application startup failure
The process crashes immediately on start. Check the application logs.
```
kubectl logs <pod> --previous
```
Look for: missing environment variable, failed database connection,
missing config file, port already in use.

### 2. Bad command or entrypoint
The container command does not exist or exits immediately.
Check `spec.containers[].command` and `spec.containers[].args` in the
Deployment manifest.

### 3. Missing ConfigMap or Secret
The pod references a ConfigMap or Secret that does not exist.
```
kubectl describe pod <pod>   # look for "Error: secret not found"
```

### 4. Liveness probe killing a slow-starting container
If the liveness probe fires before the app is ready, Kubernetes kills and
restarts the container.
Increase `initialDelaySeconds` or add a `startupProbe`.

## Diagnostic steps
1. `kubectl logs <pod> --previous` — read the last crash output
2. `kubectl describe pod <pod>` — check Events and Last State
3. Check exit code: `kubectl get pod <pod> -o json | jq '.status.containerStatuses[].lastState.terminated'`
4. Verify all referenced Secrets and ConfigMaps exist

## Remediation
- Fix the root cause (bad config, missing secret, wrong image command)
- Trigger a rolling restart once the fix is applied:
  `kubectl rollout restart deployment/<name>`
- Monitor: `kubectl rollout status deployment/<name>`

## Escalation
If restart count exceeds 20 and root cause is not obvious, escalate to the
owning team. Attach: pod description, previous logs, deployment YAML.
