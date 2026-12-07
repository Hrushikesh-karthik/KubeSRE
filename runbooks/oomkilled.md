# Runbook: OOMKilled

## Summary
A container was killed by the Linux kernel OOM (Out Of Memory) killer because
it exceeded its configured memory limit. Kubernetes reports this as exit
code 137 and last termination reason OOMKilled.

## Symptoms
- `kubectl get pods` shows STATUS = OOMKilled or CrashLoopBackOff
- `kubectl describe pod <name>` shows Last State: Terminated, Reason: OOMKilled
- Exit code 137
- Event: OOMKilling

## Common causes

### 1. Memory limit set too low
The application needs more memory than the limit allows. This is the most
common cause. The fix is to increase the memory limit.

### 2. Memory leak
The application leaks memory over time and eventually hits the limit.
Check memory usage trends before the kill:
```
kubectl top pod <pod> --containers
```

### 3. Unexpected large input
A single large request caused a spike that exceeded the limit.
Review application metrics for the time of the kill.

### 4. JVM or runtime overhead
Java, Node.js and other runtimes use more memory than the application heap.
Tune heap flags (e.g. `-Xmx`) to leave headroom for the runtime.

## Diagnostic steps
1. `kubectl describe pod <pod>` — confirm OOMKilled reason and exit code 137
2. `kubectl top pod <pod> --containers` — current memory usage
3. Check limits: `kubectl get pod <pod> -o json | jq '.spec.containers[].resources'`
4. Review application logs for memory-related errors before the kill

## Remediation
Increase the memory limit on the Deployment:
```
kubectl patch deployment <name> -p \
  '{"spec":{"template":{"spec":{"containers":[{"name":"<container>","resources":{"limits":{"memory":"<new_limit>"}}}]}}}}'
```
Start with 2x the current limit. Monitor memory usage after the change.

## Prevention
- Set both `requests` and `limits` for all containers
- Add memory usage alerts before the limit is hit (e.g. alert at 80%)
- Use Vertical Pod Autoscaler (VPA) recommendations to right-size limits

## Escalation
If OOMKills continue after doubling the limit, the application likely has
a memory leak. Escalate to the development team with heap dumps or profiler output.
