# AWS IAM and networking troubleshooting

## AccessDenied triage
1. Who am I? `aws sts get-caller-identity`. Wrong role or profile is the most common cause.
2. Decode the error if encoded: `aws sts decode-authorization-message --encoded-message <msg>`.
3. Check every layer of policy evaluation: an explicit Deny anywhere wins (SCP, RCP, permission boundary, session policy,
   identity policy, resource policy such as an S3 bucket or KMS key policy, VPC endpoint policy).
4. KMS: the key policy must allow the principal. IAM alone is not enough for keys without the root-delegation statement.
5. Cross-account: both sides must allow (identity policy in the caller account AND resource/trust policy in the target).
6. Use IAM Access Analyzer / policy simulator to confirm the fix before shipping.

## EKS pod AWS permissions
- Use EKS Pod Identity (or IRSA) per service account. Never use the node instance role for app permissions.
- Symptom "using node role" in errors means the pod identity association or service account annotation is missing.

## Connectivity triage (VPC)
- Layer by layer: DNS resolves? -> route table has a route? -> security group allows (stateful)? -> NACL allows both directions (stateless, ephemeral ports 1024-65535)? -> target listening?
- Private subnets need a NAT gateway or VPC endpoints for AWS APIs. Prefer gateway endpoints for S3/DynamoDB (free).
- Use VPC Reachability Analyzer for path analysis instead of guessing.

## DNS
- `dig +trace name` for delegation issues. Check TTLs before migrations and lower them 24-48h ahead.
- In Kubernetes: `ndots:5` causes many search-domain lookups. Use FQDNs with a trailing dot for external hosts, or tune `dnsConfig`.
