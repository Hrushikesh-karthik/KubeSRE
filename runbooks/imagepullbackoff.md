# Runbook: ImagePullBackOff

## Summary
Kubernetes cannot pull the container image. The pod stays in a Pending or
Waiting state with status ImagePullBackOff or ErrImagePull. After several
failed attempts Kubernetes enters back-off, increasing the delay between
retries.

## Symptoms
- `kubectl get pods` shows STATUS = ImagePullBackOff or ErrImagePull
- `kubectl describe pod <name>` shows Failed to pull image events
- Event message contains: manifest unknown, not found, 401 Unauthorized,
  or 403 Forbidden

## Common causes

### 1. Wrong image tag
The image tag does not exist in the registry.
Verify the tag exists: `docker pull <image>:<tag>` or check the registry UI.

### 2. Wrong image name
Typo in the image name or repository path.
Check `spec.containers[].image` in the Deployment manifest.

### 3. Private registry — missing imagePullSecret
The image is in a private registry and the pod spec does not reference a
pull secret.
```
kubectl create secret docker-registry regcred \
  --docker-server=<registry> \
  --docker-username=<user> \
  --docker-password=<password>
```
Then add `imagePullSecrets: [{name: regcred}]` to the pod spec.

### 4. Registry rate limit
Docker Hub and other public registries rate-limit unauthenticated pulls.
Add registry credentials even for public images to increase the limit.

### 5. Registry temporarily unavailable
Transient network or registry outage. Wait and retry, or mirror the image.

## Diagnostic steps
1. `kubectl describe pod <pod>` — read the full image pull error message
2. Confirm the image and tag exist: `docker pull <image>:<tag>`
3. Check if an imagePullSecret is needed and present
4. Check network access from the node to the registry

## Remediation
- Fix the image tag or name in the Deployment manifest and re-apply
- Or roll back to the last known-good image:
  `kubectl set image deployment/<name> <container>=<good-image>:<tag>`
- Monitor the rollout: `kubectl rollout status deployment/<name>`

## Escalation
If the registry is down or the image is permanently unavailable, escalate
to the team that owns the image build pipeline.
