# Read-only access for Grafana Cloud (e.g. miniraven3026.grafana.net) to query Amazon Managed Prometheus.
# Grafana signs its queries (SigV4) with an access key of this user. The key is NOT created here (its secret
# would be stored in Terraform state); create it once with:
#   aws iam create-access-key --user-name seniorops-dev-grafana-reader
# and paste it only into the Grafana Cloud data source. Steps: README > Observability > View in Grafana Cloud.

resource "aws_iam_group" "grafana_readers" {
  count = var.grafana_cloud_reader ? 1 : 0
  name  = "${local.name}-grafana-readers"
}

# Query-only: can read metrics from this one workspace, nothing else in the account.
resource "aws_iam_group_policy" "grafana_readers" {
  count = var.grafana_cloud_reader ? 1 : 0
  name  = "query-prometheus"
  group = aws_iam_group.grafana_readers[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["aps:QueryMetrics", "aps:GetSeries", "aps:GetLabels", "aps:GetMetricMetadata"]
      Resource = aws_prometheus_workspace.main.arn
    }]
  })
}

resource "aws_iam_user" "grafana_reader" {
  count = var.grafana_cloud_reader ? 1 : 0
  name  = "${local.name}-grafana-reader"
}

resource "aws_iam_user_group_membership" "grafana_reader" {
  count  = var.grafana_cloud_reader ? 1 : 0
  user   = aws_iam_user.grafana_reader[0].name
  groups = [aws_iam_group.grafana_readers[0].name]
}
