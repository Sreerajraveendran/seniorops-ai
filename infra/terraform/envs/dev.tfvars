environment = "dev"

# Pause mode: true = ~$5/month, nothing running, data kept. Change, commit, then `terraform apply`.
paused   = false
region   = "us-east-1"
vpc_cidr = "10.40.0.0/16"

# --- fill these in ---
app_domain        = "seniorops-dev.example.com" # hostname users open
hosted_zone_name  = "example.com"               # existing public Route 53 zone
google_client_id  = "REPLACE.apps.googleusercontent.com"
admin_emails      = "" # your Google email
alert_email       = "" # where alerts go
github_repository = "your-org/seniorops-ai"
tf_state_bucket   = "your-org-tfstate"
# First apply only: the image CD pushed, e.g. <account>.dkr.ecr.us-east-1.amazonaws.com/seniorops-ai:<git-sha>
image_uri = "REPLACE"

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
redis_replicas        = 0
log_retention_days    = 30
enable_grafana        = false # true needs IAM Identity Center enabled in the account
