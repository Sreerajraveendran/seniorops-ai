environment = "dev"

# Pause mode: true = ~$5/month, nothing running, data kept. Change, commit, then `terraform apply`.
paused   = false
region   = "us-east-1"
vpc_cidr = "10.40.0.0/16"

# --- fill these in ---
create_github_oidc_provider = false              # this AWS account already has it (created by another project)
app_domain                  = "seniorops.online" # hostname users open
hosted_zone_name            = "seniorops.online" # Route 53 zone (nameservers set at BigRock)
google_client_id            = "281697491494-11aoetq6003p09qeohphb8snu2f5p24g.apps.googleusercontent.com"
# admin_emails and alert_email are private: see infra/terraform/private.auto.tfvars (gitignored)
github_repository = "Sreerajraveendran/seniorops-ai"
github_owner_id   = "186459430"  # GitHub puts these immutable IDs in its OIDC tokens
github_repo_id    = "1486112417" # (public values from api.github.com/repos/Sreerajraveendran/seniorops-ai)
tf_state_bucket   = "seniorops-tfstate-122458452354"
# First apply only: the image CD pushed, e.g. <account>.dkr.ecr.us-east-1.amazonaws.com/seniorops-ai:<git-sha>
image_uri = "122458452354.dkr.ecr.us-east-1.amazonaws.com/seniorops-ai:38e18f7074cb33bad2b231df77933b1053161193"

llm_provider    = "groq"
llm_model       = "openai/gpt-oss-120b"
app_secret_keys = ["GROQ_API_KEY", "APP_SECRET_KEY", "GOOGLE_CLIENT_SECRET"]

# --- cost profile: cheapest ---
use_nat_gateway       = false # tasks get public IPs (inbound still ALB-only); saves ~$37/month
min_tasks             = 1
max_tasks             = 3
office_hours_schedule = true # 0 tasks outside Mon-Fri office hours
schedule_timezone     = "Asia/Kolkata"
db_instance_class     = "db.t4g.micro"
db_multi_az           = false
# AWS Free plan limits (raise these after upgrading the account plan):
db_backup_retention_days = 1
db_storage_autoscaling   = false
redis_replicas           = 0
log_retention_days       = 30
enable_grafana           = false # Amazon Managed Grafana (paid, needs IAM Identity Center)
grafana_cloud_reader     = true  # read-only IAM user so Grafana Cloud can query Managed Prometheus
