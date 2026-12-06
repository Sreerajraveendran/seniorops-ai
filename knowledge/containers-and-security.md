# Container image and runtime standards

## Dockerfile standards
- Multi-stage builds: build tools stay in the builder stage. The runtime is slim, distroless or chainguard.
- Pin base images by digest in production. Rebuild weekly for patches (Renovate/Dependabot).
- Run as non-root (`USER 10001`), read-only root filesystem, and no shell in the final image where possible.
- Order layers for caching: copy the lockfile and install deps, then copy source.
- One process per container. Use exec-form `CMD`/`ENTRYPOINT` so signals reach the app. Handle SIGTERM.
- No secrets in build args or layers. Use BuildKit `--mount=type=secret`.

## Kubernetes workload baseline
- `resources.requests` on every container, and memory limits. CPU limits are optional (they cause throttling). Prefer requests plus HPA.
- `securityContext`: runAsNonRoot, allowPrivilegeEscalation=false, readOnlyRootFilesystem, drop ALL capabilities, seccomp RuntimeDefault.
- PodDisruptionBudget plus at least 2 replicas spread across zones (`topologySpreadConstraints`).
- NetworkPolicy default-deny per namespace, then allow explicitly.
- Liveness, readiness and startup probes on separate concerns. Set `terminationGracePeriodSeconds` longer than the app's drain time.
- Secrets come from a secret manager via External Secrets Operator or CSI driver, never committed to git.
