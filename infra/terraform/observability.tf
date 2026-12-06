# Metrics: ADOT sidecar scrapes /metrics -> Amazon Managed Prometheus (AMP).
# Alerts: the existing observability/alerts.yml rules run in AMP -> Alertmanager -> SNS -> email.
# Dashboards: Amazon Managed Grafana (optional; needs IAM Identity Center).

resource "aws_prometheus_workspace" "main" {
  alias = local.name
}

resource "aws_prometheus_rule_group_namespace" "slo" {
  name         = "seniorops-slo"
  workspace_id = aws_prometheus_workspace.main.id
  data         = file("${path.module}/../../observability/alerts.yml")
}

# ----------------------------------------------------------------------------- alert delivery
resource "aws_sns_topic" "alerts" {
  name              = "${local.name}-alerts"
  kms_master_key_id = "alias/aws/sns"
}

resource "aws_sns_topic_policy" "alerts" {
  arn = aws_sns_topic.alerts.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AllowAMPPublish"
      Effect    = "Allow"
      Principal = { Service = "aps.amazonaws.com" }
      Action    = ["sns:Publish", "sns:GetTopicAttributes"]
      Resource  = aws_sns_topic.alerts.arn
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        ArnEquals    = { "aws:SourceArn" = aws_prometheus_workspace.main.arn }
      }
    }]
  })
}

resource "aws_sns_topic_subscription" "alerts_email" {
  count     = nonsensitive(var.alert_email != "") ? 1 : 0 # reveals only whether an email is set
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_prometheus_alert_manager_definition" "main" {
  workspace_id = aws_prometheus_workspace.main.id
  definition   = <<-EOT
    alertmanager_config: |
      route:
        receiver: sns
        group_by: [alertname]
        group_wait: 30s
        group_interval: 5m
        repeat_interval: 4h
      receivers:
        - name: sns
          sns_configs:
            - topic_arn: ${aws_sns_topic.alerts.arn}
              sigv4:
                region: ${var.region}
              subject: "[${var.environment}] SeniorOps alert"
  EOT
  depends_on   = [aws_sns_topic_policy.alerts]
}

# ----------------------------------------------------------------------------- ADOT collector config
resource "aws_ssm_parameter" "adot_config" {
  name = "/${local.name}/adot-config"
  type = "SecureString" # AWS-managed key; ECS reads it without extra KMS permissions
  value = yamlencode({
    extensions = {
      sigv4auth = { region = var.region, service = "aps" }
    }
    receivers = {
      prometheus = {
        config = {
          global = {
            scrape_interval = "15s"
            external_labels = { environment = var.environment }
          }
          scrape_configs = [{
            job_name        = "seniorops"
            metrics_path    = "/metrics"
            static_configs  = [{ targets = ["localhost:8000"] }]
            scrape_interval = "15s"
          }]
        }
      }
    }
    processors = { batch = {} }
    exporters = {
      prometheusremotewrite = {
        endpoint                         = "${aws_prometheus_workspace.main.prometheus_endpoint}api/v1/remote_write"
        auth                             = { authenticator = "sigv4auth" }
        resource_to_telemetry_conversion = { enabled = true }
      }
    }
    service = {
      extensions = ["sigv4auth"]
      pipelines = {
        metrics = {
          receivers  = ["prometheus"]
          processors = ["batch"]
          exporters  = ["prometheusremotewrite"]
        }
      }
    }
  })
}

# ----------------------------------------------------------------------------- Grafana (optional)
resource "aws_iam_role" "grafana" {
  count = var.enable_grafana ? 1 : 0
  name  = "${local.name}-grafana"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "grafana.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id } }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "grafana_prometheus" {
  count      = var.enable_grafana ? 1 : 0
  role       = aws_iam_role.grafana[0].name
  policy_arn = "arn:aws:iam::aws:policy/AmazonPrometheusQueryAccess"
}

resource "aws_grafana_workspace" "main" {
  count                    = var.enable_grafana ? 1 : 0
  name                     = local.name
  account_access_type      = "CURRENT_ACCOUNT"
  authentication_providers = ["AWS_SSO"]
  permission_type          = "SERVICE_MANAGED"
  data_sources             = ["PROMETHEUS"]
  role_arn                 = aws_iam_role.grafana[0].arn
}
