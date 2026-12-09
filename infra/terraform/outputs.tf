output "app_url" {
  value = "https://${var.app_domain}"
}

output "frontend_bucket" {
  description = "CD uploads app/static/index.html here"
  value       = aws_s3_bucket.frontend.id
}

output "cloudfront_distribution_id" {
  value = aws_cloudfront_distribution.app.id
}

output "cloudfront_domain" {
  value = aws_cloudfront_distribution.app.domain_name
}

output "google_redirect_uri" {
  description = "Add this to the Google OAuth client's authorized redirect URIs"
  value       = "https://${var.app_domain}/v1/auth/google/callback"
}

output "ecs_cluster_name" {
  value = aws_ecs_cluster.main.name
}

output "ecs_service_name" {
  value = aws_ecs_service.app.name
}

output "task_family" {
  value = aws_ecs_task_definition.app.family
}

output "ecr_repository_url" {
  value = aws_ecr_repository.app.repository_url
}

output "app_secret_name" {
  description = "Put LLM keys, APP_SECRET_KEY and GOOGLE_CLIENT_SECRET here"
  value       = aws_secretsmanager_secret.app.name
}

output "uploads_bucket" {
  value = aws_s3_bucket.uploads.id
}

output "db_endpoint" {
  value = aws_db_instance.main.address
}

output "amp_workspace_id" {
  value = aws_prometheus_workspace.main.id
}

output "amp_query_url" {
  description = "Prometheus server URL for the Grafana Cloud data source (Amazon Managed Service for Prometheus)"
  value       = trimsuffix(aws_prometheus_workspace.main.prometheus_endpoint, "/")
}

output "grafana_reader_user" {
  description = "Create its access key once: aws iam create-access-key --user-name <this>"
  value       = var.grafana_cloud_reader ? aws_iam_user.grafana_reader[0].name : ""
}

output "grafana_url" {
  value = var.enable_grafana ? "https://${aws_grafana_workspace.main[0].endpoint}" : ""
}

output "log_group" {
  value = aws_cloudwatch_log_group.app.name
}

output "gha_plan_role_arn" {
  value = aws_iam_role.gha_plan.arn
}

output "gha_deploy_role_arn" {
  value = aws_iam_role.gha_deploy.arn
}
