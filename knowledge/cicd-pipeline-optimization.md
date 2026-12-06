# CI/CD pipeline standards and optimization

## Speed checklist (in order of typical impact)
1. Cache dependencies keyed on the lockfile hash (actions/cache, setup-* `cache:` inputs, uv/npm/pnpm caches).
2. Docker: BuildKit with registry or GHA layer cache (`cache-from/cache-to type=gha,mode=max`). Order
   Dockerfile layers from least to most frequently changed (deps before source).
3. Run independent jobs in parallel (lint, unit tests, security scans). Use `needs:` only for real dependencies.
4. Path filters: skip infra jobs when only app code changed, and vice versa.
5. `concurrency: { group: ${{ github.workflow }}-${{ github.ref }}, cancel-in-progress: true }` for PRs.
6. Shard slow test suites (pytest-xdist, jest --shard) and fail fast on lint.
7. Use larger runners only for the critical path. Measure with workflow timing before buying compute.

## Security baseline
- OIDC federation to cloud (no long-lived cloud keys in CI secrets).
- Least-privilege `permissions:` at workflow level (default `contents: read`).
- Pin third-party actions to a full commit SHA. Keep them updated with Dependabot.
- Secret scanning (gitleaks), dependency audit, IaC scan (checkov), image scan (trivy) that fails on HIGH/CRITICAL with fixes available.
- Generate an SBOM and provenance attestations for images. Deploy by digest.

## Deployment strategy
- Build once, promote the same artifact (image digest) through dev, staging and prod.
- Prod requires an environment protection rule (manual approval) plus automated smoke tests.
- Use `helm upgrade --install --atomic --wait --timeout 10m` so a failed rollout auto-rolls back.
- Canary or blue/green for high-risk services (Argo Rollouts / Flagger) with metric-based analysis.
