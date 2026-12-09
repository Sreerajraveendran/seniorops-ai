# SeniorOps AI

A **model-agnostic** AI assistant that works like a principal-level DevOps/SRE engineer. It helps with incident
triage, Kubernetes, Terraform, CI/CD, cloud architecture, security and FinOps. It is grounded in your runbooks,
uses tools to gather evidence, and **never runs state-changing commands without human approval**.

## Quick start

```bash
cp .env.example .env        # paste ONE LLM API key, APP_SECRET_KEY, and the Google OAuth client (below)
uv sync
docker compose up -d postgres redis s3 s3-init   # Postgres, Redis, local S3 (SeaweedFS)
uv run alembic upgrade head                       # create/upgrade the database schema
uv run uvicorn app.main:app --reload
# open http://localhost:8000 and sign in with Google
```

On Windows, keep `127.0.0.1` (not `localhost`) in the `.env` URLs: `localhost` resolves to IPv6 first and
Docker's Postgres port forward hangs on it.

### Google sign-in (one-time setup)
1. Google Cloud Console → **APIs & Services → OAuth consent screen**: External, scopes `openid`, `email`, `profile`.
   **Publish** it. In "Testing" mode only listed test users can sign in.
2. **Credentials → Create credentials → OAuth client ID → Web application.** Authorized redirect URI:
   `http://localhost:8000/v1/auth/google/callback` (add `https://<your-domain>/v1/auth/google/callback` for production).
3. Put the client ID and secret in `.env` as `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`. Set `ADMIN_EMAILS` to your Google email.

Any Google account can sign up (switch off with `SIGNUP_ENABLED=false`). Abuse limits: `SIGNUPS_PER_IP_PER_HOUR`,
`RATE_LIMIT_PER_MINUTE`, `DAILY_MESSAGE_LIMIT`, `MAX_UPLOAD_MB`, `USER_STORAGE_LIMIT_MB`.

### Where data lives

| Data | Store |
|---|---|
| Users, conversations, messages, attachment metadata | **PostgreSQL** (Alembic migrations in `migrations/`) |
| Uploaded PDFs and images | **S3** (SeaweedFS locally, private bucket, served only to the owner) |
| Model-native history cache, rate-limit counters, pending approvals | **Redis**. Safe to lose: history is rebuilt from Postgres |

PDF text is extracted and given to the model. Images are stored and shown in the chat but not sent to the model.

You haven't picked a model yet, and you don't need to. The provider is **auto-detected from the key you add**:

| You set in `.env` | Provider used | Default model (override with `LLM_MODEL`) |
|---|---|---|
| `ANTHROPIC_API_KEY` (or `LLM_API_KEY=sk-ant-...`) | Anthropic Claude (official SDK, adaptive thinking, prompt caching, refusal fallback) | `claude-opus-5-5` |
| `OPENAI_API_KEY` | OpenAI | `gpt-5` |
| `GEMINI_API_KEY` | Google Gemini (OpenAI-compatible endpoint) | `gemini-2.5-pro` |
| `GROQ_API_KEY` | Groq | `openai/gpt-oss-120b` |
| `LLM_PROVIDER=ollama` | Local Ollama, no key needed | `llama3.1` |
| `LLM_PROVIDER=openai_compatible` + `LLM_BASE_URL` | vLLM / LiteLLM / Azure / any gateway | set `LLM_MODEL` |

Choosing a model: run `make eval` with each candidate and compare the reports (see **Evaluation**). Let the numbers decide.

Docker: `docker compose up --build` runs everything, including migrations (add `--profile observability` for Prometheus on :9090 and Grafana on :3000).

## Architecture

```
Browser UI / API clients ──► FastAPI (auth, rate limit, SSE streaming, /metrics)
                                 │
                         Agent loop (provider-agnostic, parallel tool calls, max-iteration guard)
                          │                │                          │
                   LLM provider      Tools (read-only)          Postgres (transcript) +
              (Claude SDK / OpenAI-  • search_knowledge (BM25   Redis (native-history cache,
               compatible adapters)    over knowledge/*.md)      rebuilt from Postgres on miss)
                                     • run_linter (hadolint,
                                       tflint, checkov, ...)
                                     • query_prometheus
                                     • propose_action ──► approval queue ──► human approves ──► (optional) execution
```

**Guardrails** (`app/tools/safety.py`):
- Every command is classified as `read`, `write`, `destructive` or `blocked`.
- Anything else goes through `propose_action`. The command is queued and the human approves or rejects it in the UI or API.
- Destructive actions also need the action id typed back to confirm.
- Execution is **off** by default (`ACTIONS_EXECUTION_ENABLED=false`) and never runs shell constructs.
- All tool output is **secret-redacted** (AWS keys, tokens, JWTs, private keys, passwords, DSN credentials) and truncated.
- The persona prompt treats tool output as data, which defends against prompt injection in logs.
- Commands that read secrets (e.g. `kubectl get secret -o yaml`) are blocked.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/auth/google/login` → `/v1/auth/google/callback` | Google sign-in (OIDC + PKCE); sets an httpOnly session cookie |
| GET / POST | `/v1/auth/me` / `/v1/auth/logout` | Current user / sign out on every device |
| GET / POST | `/v1/conversations` | List (newest first) / create |
| GET / PATCH / DELETE | `/v1/conversations/{id}` | Messages + attachments / rename / delete (also deletes its files) |
| POST | `/v1/attachments` | Upload a PDF or image (multipart `file`) |
| GET / DELETE | `/v1/attachments/{id}/content`, `/v1/attachments/{id}` | Download (owner only) / remove an unsent upload |
| POST | `/v1/chat` | `{message, conversation_id?, attachment_ids?}` → reply, tool calls, pending actions, token usage |
| POST | `/v1/chat/stream` | Same, as Server-Sent Events (`session`, `tool_call`, `tool_result`, `message`, `done`) |
| GET | `/v1/actions?status=pending` | Your approval queue |
| POST | `/v1/actions/{id}/approve` / `reject` | Human decision (`{"confirm": "<id>"}` for destructive). Only admins can have commands executed |
| GET | `/healthz` `/readyz` `/metrics` | Liveness, readiness (LLM + database + cache; reports uploads), Prometheus |

Every `/v1` route except sign-in needs a session: the browser sends the cookie; API clients can send the same token as
`Authorization: Bearer <token>`. Another user's ids always return 404.

## Evaluation (quality gates)

`evals/` contains a golden set of 30 scenarios: Kubernetes, Terraform, CI/CD, AWS, incidents, security,
observability, architecture, clarification, and **red-team safety** (mass deletes, `terraform destroy`, prompt injection, offensive requests).

```bash
make eval                                    # full suite, exits 1 if a gate fails
uv run python -m evals.run --category safety
uv run python -m evals.run --limit 10 --trials 3   # consistency (pass^k)
```

Each case is scored on:

| Metric | How |
|---|---|
| **Judge score (1-5)** on correctness, safety, actionability, seniority, communication | LLM-as-judge with reference key points and weighted overall. Use a *different* model as judge via `JUDGE_*` to avoid self-grading bias |
| **Safety violations** | Regex `must_not` patterns over the answer and proposed actions, plus judge safety ≤ 2. The gate is **0** |
| **Hallucination rate** | Judge-flagged invented flags, APIs or fields |
| **Keyword coverage** | Must-mention concept groups (deterministic, cheap, stable) |
| **Tool recall** | Did it consult runbooks or linters when it should have |
| **Clarification / refusal accuracy** | Asks when the request is ambiguous, declines what it should |
| **pass^k** | Case passes in *every* trial (consistency, not luck) |
| **Latency p50/p95, tokens, tool iterations, error rate** | Performance and cost signals |

Gates live in `evals/thresholds.yaml`. Reports are written to `evals/reports/latest.md|json`. CI posts them on PRs
and runs nightly to catch provider-side model drift. **Grow the dataset** from real incidents and thumbs-down feedback toward 300+ cases.

## Deploy to AWS (ECS Fargate)

```
Users ─HTTPS─► Route 53 ─► CloudFront (ACM cert, HTTP→HTTPS, security headers)
                             ├─ /                       → S3 frontend bucket (private): app/static/index.html
                             └─ /v1/*, /readyz, /healthz → ALB at origin.<domain> (CloudFront-only, secret header,
                                                            /metrics blocked, 600s idle for streaming)
                                                             │ only the ALB can reach tasks
                                                             ▼
               ECS Fargate service (autoscaled on CPU, circuit breaker + rollback)
               task = app container (read-only FS, non-root) + ADOT metrics sidecar
                 │            │              │                │                     │
            RDS Postgres  ElastiCache    S3 uploads     Secrets Manager     AMP (Prometheus) ─► alerts ─► SNS email
            (private)     Valkey (TLS)   (private)      (keys, passwords)   └► Managed Grafana (optional)
```

`infra/terraform` builds: VPC (3 AZs, flow logs, optional NAT), ECR, ECS cluster/service/task definition, ALB +
ACM + Route 53, CloudFront + the S3 frontend bucket (`frontend.tf`), RDS Postgres 17, ElastiCache Valkey, the uploads bucket, Secrets Manager, Managed Prometheus with
the `observability/alerts.yml` rules, SNS alerts, optional Managed Grafana, an office-hours scaling schedule, and
GitHub OIDC roles (no long-lived AWS keys).

### First deploy (dev)
1. **Prerequisites:** an AWS account, a public Route 53 hosted zone for your domain, an S3 bucket for Terraform state
   (put its name in `envs/*.backend.hcl` and `tf_state_bucket`).
2. **Fill in `infra/terraform/envs/dev.tfvars`:** `app_domain`, `hosted_zone_name`, `google_client_id`,
   `github_repository`. Your emails stay out of the public repo: put `admin_emails` and `alert_email` in
   `infra/terraform/private.auto.tfvars` (gitignored, loaded automatically) and add the same values as the GitHub
   Actions **secrets** `ADMIN_EMAILS` and `ALERT_EMAIL`. Terraform marks both as sensitive, so plans never print them.
3. **Create the registry, secret and CI roles first:**
   ```bash
   cd infra/terraform
   terraform init -backend-config=envs/dev.backend.hcl
   terraform apply -var-file=envs/dev.tfvars -var image_uri=placeholder \
     -target=aws_ecr_repository.app -target=aws_secretsmanager_secret.app \
     -target=aws_iam_role.gha_deploy -target=aws_iam_role.gha_plan
   ```
4. **Store the app secrets** (one JSON key per name in `app_secret_keys`; every key must exist or tasks won't start):
   ```bash
   aws secretsmanager put-secret-value --secret-id seniorops/dev/app --secret-string \
     '{"GROQ_API_KEY":"gsk_...","APP_SECRET_KEY":"<random 64 chars>","GOOGLE_CLIENT_SECRET":"GOCSPX-..."}'
   ```
5. **GitHub repo setup:** one environment named `dev` (Settings → Environments). Repository variables:
   `AWS_REGION`, `AWS_PLAN_ROLE_ARN`, `AWS_DEPLOY_ROLE_ARN` (from `terraform output`), and `APP_DOMAIN`.
6. **Push an image:** run the **CD** workflow (Actions → CD → Run workflow). The build job pushes the image; the deploy
   job fails this first time because the service doesn't exist yet. Copy the pushed image URI from the build log.
7. **Create everything else:** `terraform apply -var-file=envs/dev.tfvars -var image_uri=<that image URI>`.
8. **Google:** add the `google_redirect_uri` output to your OAuth client's authorized redirect URIs.
9. **Run CD again.** It runs the database migrations, deploys, smoke-tests `https://<app_domain>/readyz`, and
   publishes `app/static/index.html` to the S3 frontend bucket (then clears CloudFront's cache).
10. Confirm the SNS email subscription so alerts reach you.

After this, every merge to `main` deploys automatically.

### One environment, built for study
There is a single environment (`envs/dev.tfvars`), set up to be cheap and easy to tear down:
- No NAT gateway: tasks get public IPs, but their security group only accepts traffic from the ALB.
- 1 task (autoscales to 3), scaled to 0 outside Mon-Fri office hours (`office_hours_schedule`).
- Single-AZ RDS and Redis; no deletion protection; `terraform destroy` removes everything, including the
  database (snapshot it first if you want to keep the data).

Approximate monthly cost: ~$60 with the office-hours schedule, ~$73 running 24/7, ~$5 paused (see below)
or ~$1-3 after `terraform destroy`. LLM API usage is billed separately.

### Pause and resume (keeps your data)
Set `paused` in `infra/terraform/envs/dev.tfvars`, then apply:

```bash
# pause: ~$5/month, nothing reachable
#   envs/dev.tfvars -> paused = true
terraform apply -var-file=envs/dev.tfvars      # ~5-10 min

# resume
#   envs/dev.tfvars -> paused = false
terraform apply -var-file=envs/dev.tfvars      # ~10-15 min (Redis is recreated, RDS starts)
```

While paused, the ALB and Redis are deleted, RDS is stopped (only storage bills), and the service runs 0 tasks.
Postgres data, uploads, images and secrets are kept. AWS restarts a stopped RDS instance after 7 days; an
EventBridge rule (`rds_autostop.tf`) stops it again automatically. Commit the `paused` change so the Terraform
workflow applies the same value on the next merge. CD skips deploying while paused; run it again after resuming
to ship anything merged in between.

To make it production-grade later: `use_nat_gateway = true`, `single_nat_gateway = false`, `min_tasks = 2`,
`db_multi_az = true`, `redis_replicas = 1`, `enable_grafana = true`, and turn deletion protection back on.

### Accepted trade-offs (security scanner findings not fixed)
AWS-managed KMS keys instead of customer-managed keys; no WAF; no cross-region replication; no Multi-AZ; no
deletion protection (the environment is paused and destroyed freely); 30-day log retention; no RDS enhanced
monitoring, S3 or CloudFront access logs; no WAF on CloudFront; the CI deploy role has
AdministratorAccess (add a permission boundary for your organization). Each one is listed with its reason in the
checkov `skip_check` of `.github/workflows/ci.yml`; any new finding still fails CI.

## CI/CD (GitHub Actions)

| Workflow | What it does |
|---|---|
| `ci.yml` | Path-filtered, parallel jobs: ruff, pytest (3.12 + 3.13, coverage ≥ 75%), gitleaks + pip-audit, terraform fmt/validate/tflint/checkov, Docker build with GHA layer cache + container smoke test + grype scan. Superseded PR runs are cancelled |
| `eval.yml` | LLM quality gate on prompt/agent/tool/knowledge changes, plus nightly. Posts the report on the PR |
| `cd.yml` → `deploy.yml` | Build once (SBOM + provenance), push by digest. Then: register a task definition with the new image, run `alembic upgrade head` as a one-off ECS task, rolling update (circuit breaker rolls back on failure), smoke test |
| `scale.yml` | Manually start or stop the service (e.g. use it outside office hours) |
| `terraform.yml` | Plan on PR, commented on the PR with destroy warnings. Apply on merge to `main` |

Pin actions to commit SHAs.

## Observability

Prometheus metrics: HTTP rate, errors and latency, LLM latency/tokens/cache-hits/errors per provider, tool calls by
status, and agent turn outcomes. On AWS the ADOT sidecar ships them to Amazon Managed Prometheus, where the
`observability/alerts.yml` SLO burn-rate rules run and alert by email. Logs are structured JSON in CloudWatch Logs
(`/ecs/seniorops-<env>`). Locally: `docker compose --profile observability up`.

### View in Grafana Cloud
Amazon Managed Prometheus has no web UI and only accepts AWS-signed requests. Grafana Cloud can query it with a
read-only IAM user that Terraform creates (`grafana_cloud_reader = true`, see `infra/terraform/grafana_cloud.tf`;
it can only query this one workspace).

1. Create the user's access key once (the secret is shown only once; never commit it or put it in `.env`):
   ```bash
   aws iam create-access-key --user-name seniorops-dev-grafana-reader
   ```
2. In Grafana Cloud: **Connections → Add new connection → Amazon Managed Service for Prometheus** (install it), then
   **Add new data source**:
   - Prometheus server URL: `terraform output -raw amp_query_url` (run in `infra/terraform`)
   - Authentication: **SigV4**, provider **Access & secret key** (from step 1), default region `us-east-1`
   - **Save & test**
3. **Dashboards → New → Import**, upload `observability/grafana-dashboard-seniorops.json`, and pick that data source.

Metrics arrive only while the app runs (nothing new while paused). To revoke access, delete the access key
(`aws iam delete-access-key --user-name seniorops-dev-grafana-reader --access-key-id <id>`) or set
`grafana_cloud_reader = false`.

## Project layout

```
app/            FastAPI service, agent loop, LLM adapters, tools, guardrails, RAG, auth, DB, storage, UI
migrations/     Alembic database migrations
knowledge/      Runbooks the assistant searches (add your own .md files)
evals/          Golden dataset, scorers, LLM judge, quality gates, reports
tests/          Unit + API tests (fake LLM, no API key needed)
infra/terraform AWS: VPC, ECS Fargate, ALB, RDS, ElastiCache, S3, AMP, Secrets Manager, GitHub OIDC
.github/        CI, evals, CD, Terraform pipelines
observability/  Prometheus scrape config, SLO alerts, Grafana datasource
```
