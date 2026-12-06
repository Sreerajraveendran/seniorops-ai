# Kubernetes pod failures runbook

## CrashLoopBackOff triage
The container starts and exits repeatedly; kubelet backs off restarts (10s, 20s ... up to 5m).
1. `kubectl get pods -n <ns> -o wide` - note RESTARTS, node, age.
2. `kubectl describe pod <pod> -n <ns>` - read *Last State* (exit code, reason) and Events.
3. `kubectl logs <pod> -n <ns> --previous` - logs of the crashed container, not the new one.
4. Exit code map: 1 = app error; 137 = SIGKILL (OOMKilled or liveness failure); 139 = segfault;
   143 = SIGTERM (graceful shutdown took too long); 126/127 = command not executable / not found.
5. Correlate with the last change: `kubectl rollout history deploy/<name> -n <ns>`.
Mitigation when a deploy caused it: `kubectl rollout undo deploy/<name> -n <ns>` then investigate.

## OOMKilled
- Confirm: `kubectl describe pod` shows `Reason: OOMKilled`, exit code 137.
- Check usage vs limit: `kubectl top pod <pod> --containers` and the
  `container_memory_working_set_bytes` metric against `kube_pod_container_resource_limits`.
- JVM: set `-XX:MaxRAMPercentage=75` so the heap respects the container limit. Node.js:
  `--max-old-space-size` at about 75% of the limit.
- Fix by right-sizing (requests = p95 usage, limit = about 1.5x) or fixing the leak. Don't just keep raising the limit.

## Liveness / readiness probe failures
- Liveness kills the container; readiness only removes it from Service endpoints.
- Never make liveness depend on downstream services (DB, other APIs). Restarting won't fix them and causes cascading restarts.
- Slow starters: use a `startupProbe` instead of a large `initialDelaySeconds`.

## ImagePullBackOff
- `describe` Events show the registry error: 401/403 = imagePullSecret or IRSA/node role missing ECR pull; `manifest unknown` = wrong tag.
- Prefer immutable tags or digests. Never deploy `:latest` to production.

## Pending pods
- `FailedScheduling` events: insufficient cpu/memory, taints without tolerations, node affinity, PVC zone mismatch.
- Check cluster autoscaler / Karpenter logs if nodes aren't being added.
