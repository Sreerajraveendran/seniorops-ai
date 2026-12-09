variable "environment" {
  description = "Name suffix for resources and the GitHub environment allowed to deploy (single environment)"
  type        = string
  default     = "dev"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

# ----------------------------------------------------------------------------- network
variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
}

variable "use_nat_gateway" {
  description = "false = no NAT (saves ~$37/month): tasks run in public subnets with a public IP, inbound only from the ALB"
  type        = bool
  default     = true
}

variable "single_nat_gateway" {
  description = "true saves cost; false = one NAT per AZ so an AZ outage cannot cut off LLM access"
  type        = bool
  default     = true
}

# ----------------------------------------------------------------------------- DNS / TLS
variable "app_domain" {
  description = "Public hostname of the app, e.g. seniorops.example.com"
  type        = string
}

variable "hosted_zone_name" {
  description = "Existing public Route 53 hosted zone that contains app_domain, e.g. example.com"
  type        = string
}

# ----------------------------------------------------------------------------- pause mode
variable "paused" {
  description = <<-EOT
    true = pause: delete the ALB and Redis, stop RDS, run 0 tasks (~$5/month; data in Postgres and S3 is kept).
    false = running. Set it in envs/dev.tfvars (not with -var) so CI applies the same value.
  EOT
  type        = bool
  default     = false
}

# ----------------------------------------------------------------------------- service
variable "image_uri" {
  description = "Initial container image (ECR url:tag). After the first apply, CD owns the image."
  type        = string
}

variable "cpu_architecture" {
  description = "X86_64, or ARM64 (~20% cheaper; needs a multi-arch image build)"
  type        = string
  default     = "X86_64"
  validation {
    condition     = contains(["X86_64", "ARM64"], var.cpu_architecture)
    error_message = "cpu_architecture must be X86_64 or ARM64."
  }
}

variable "task_cpu" {
  description = "Task CPU units (app + metrics sidecar)"
  type        = number
  default     = 512
}

variable "task_memory" {
  description = "Task memory in MiB (app + metrics sidecar)"
  type        = number
  default     = 1024
}

variable "min_tasks" {
  type    = number
  default = 1
}

variable "max_tasks" {
  type    = number
  default = 3
}

variable "office_hours_schedule" {
  description = "Scale to 0 tasks outside office hours (Mon-Fri) to save cost"
  type        = bool
  default     = false
}

variable "schedule_timezone" {
  description = "IANA timezone for the office-hours schedule"
  type        = string
  default     = "Asia/Kolkata"
}

variable "office_hours_start" {
  description = "Hour (0-23) tasks start on weekdays"
  type        = number
  default     = 8
}

variable "office_hours_end" {
  description = "Hour (0-23) tasks stop on weekdays"
  type        = number
  default     = 20
}

variable "log_retention_days" {
  type    = number
  default = 30
}

# ----------------------------------------------------------------------------- app config (non-secret)
variable "llm_provider" {
  description = "LLM_PROVIDER (empty = auto-detect from the key present)"
  type        = string
  default     = ""
}

variable "llm_model" {
  description = "LLM_MODEL (empty = provider default)"
  type        = string
  default     = ""
}

variable "google_client_id" {
  description = "Google OAuth client ID (public). The client secret goes in the app secret."
  type        = string
}

variable "admin_emails" {
  description = "Comma-separated Google emails that become admins. Private: set in private.auto.tfvars (local) and the ADMIN_EMAILS GitHub secret (CI)."
  type        = string
  default     = ""
  sensitive   = true
}

variable "signup_enabled" {
  type    = bool
  default = true
}

variable "daily_message_limit" {
  type    = number
  default = 100
}

variable "app_secret_keys" {
  description = "JSON keys of the seniorops/<env>/app secret injected as env vars. Every key must exist in the secret, or tasks fail to start."
  type        = list(string)
  default     = ["GROQ_API_KEY", "APP_SECRET_KEY", "GOOGLE_CLIENT_SECRET"]
}

# ----------------------------------------------------------------------------- data stores
variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}

variable "db_multi_az" {
  type    = bool
  default = false
}

variable "db_allocated_storage" {
  description = "GiB; storage autoscaling grows it up to 5x"
  type        = number
  default     = 20
}

variable "db_backup_retention_days" {
  description = "Automated backup retention. The AWS Free plan allows at most 1."
  type        = number
  default     = 7
}

variable "db_storage_autoscaling" {
  description = "Let RDS grow storage up to 5x automatically. Off on the AWS Free plan (20 GB limit)."
  type        = bool
  default     = true
}

variable "redis_node_type" {
  type    = string
  default = "cache.t4g.micro"
}

variable "redis_replicas" {
  description = "0 = single node; 1+ = replicas with automatic failover across AZs"
  type        = number
  default     = 0
}

# ----------------------------------------------------------------------------- observability
variable "alert_email" {
  description = "Email for alerts (confirm the SNS subscription email). Empty = none. Private: private.auto.tfvars / ALERT_EMAIL secret."
  type        = string
  default     = ""
  sensitive   = true
}

variable "grafana_cloud_reader" {
  description = "Create a read-only IAM user so Grafana Cloud can query Managed Prometheus (grafana_cloud.tf)"
  type        = bool
  default     = false
}

variable "enable_grafana" {
  description = "Amazon Managed Grafana. Requires IAM Identity Center to be enabled in the account."
  type        = bool
  default     = false
}

# ----------------------------------------------------------------------------- CI
variable "github_repository" {
  description = "owner/repo allowed to assume CI roles via OIDC"
  type        = string
}

variable "github_owner_id" {
  description = "Numeric GitHub user/org ID (https://api.github.com/repos/OWNER/REPO -> owner.id). Public, not secret."
  type        = string
  default     = ""
}

variable "github_repo_id" {
  description = "Numeric GitHub repository ID (https://api.github.com/repos/OWNER/REPO -> id). Public, not secret."
  type        = string
  default     = ""
}

variable "create_github_oidc_provider" {
  description = "Set false if the AWS account already has the GitHub OIDC provider (e.g. from another project)"
  type        = bool
  default     = true
}

variable "tf_state_bucket" {
  description = "S3 bucket holding Terraform state (CI plan role needs read + lockfile write)"
  type        = string
}
