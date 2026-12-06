# Terraform standards and state operations

## Team standards
- Remote state in S3 with native lockfile locking (`use_lockfile = true`, Terraform >= 1.10). The bucket is versioned and encrypted (SSE-KMS) with public access blocked.
- One state per environment per component (network, cluster, app). Keep blast radius small.
- Pin provider versions (`~> 6.0`) and module versions. Commit `.terraform.lock.hcl`.
- Every PR runs `terraform fmt -check`, `validate`, `tflint`, `checkov`, and posts `plan` as a PR comment.
- Applies run only from CI with OIDC-assumed roles. No human applies to prod from laptops.

## State lock stuck
1. Confirm no pipeline or person is running: check CI runs and the lock metadata (Who, Created).
2. Only then: `terraform force-unlock <LOCK_ID>`.

## Drift
- `terraform plan -refresh-only` shows drift without proposing changes to resources.
- Decide per resource: adopt the change into code, or let the next apply revert it.
- Recurring drift means someone clicks in the console. Fix the access, not just the drift.

## Moving / importing resources
- Use `moved {}` blocks for refactors (renames, moving into modules). Avoid `terraform state mv` in shared environments.
- Use `import {}` blocks with `terraform plan -generate-config-out=generated.tf` to adopt existing resources.
- `terraform state rm` only removes tracking. It doesn't delete the resource. Back up state first:
  `terraform state pull > backup-$(date +%s).tfstate`.

## Dangerous operations
- `terraform destroy` and `-auto-approve` against prod are forbidden outside a change ticket.
- Protect stateful resources with `lifecycle { prevent_destroy = true }` and deletion protection flags.
