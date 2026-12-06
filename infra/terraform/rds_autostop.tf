# While paused: AWS automatically starts a stopped RDS instance after 7 days. This EventBridge rule
# catches the "DB instance started" event and runs the AWS-managed SSM automation that stops it again.
# The rule exists only while paused, and is removed before the instance is started on resume.

resource "aws_iam_role" "rds_autostop" {
  count = var.paused ? 1 : 0
  name  = "${local.name}-rds-autostop"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = ["events.amazonaws.com", "ssm.amazonaws.com"] }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "rds_autostop" {
  count = var.paused ? 1 : 0
  name  = "stop-rds"
  role  = aws_iam_role.rds_autostop[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["ssm:StartAutomationExecution"]
        Resource = "arn:aws:ssm:${var.region}:*:automation-definition/AWS-StopRdsInstance:*"
      },
      {
        Effect   = "Allow"
        Action   = ["iam:PassRole"]
        Resource = aws_iam_role.rds_autostop[0].arn
      },
      {
        Effect   = "Allow"
        Action   = ["rds:StopDBInstance", "rds:DescribeDBInstances"]
        Resource = aws_db_instance.main.arn
      }
    ]
  })
}

resource "aws_cloudwatch_event_rule" "rds_started" {
  count       = var.paused ? 1 : 0
  name        = "${local.name}-rds-started-while-paused"
  description = "RDS was auto-started after 7 days stopped; stop it again"
  event_pattern = jsonencode({
    source        = ["aws.rds"]
    "detail-type" = ["RDS DB Instance Event"]
    resources     = [aws_db_instance.main.arn]
    detail        = { EventID = ["RDS-EVENT-0088"] } # "DB instance has been started"
  })
  # Created after the instance is stopped (pause); destroyed before it is started (resume).
  depends_on = [aws_rds_instance_state.main]
}

resource "aws_cloudwatch_event_target" "stop_rds" {
  count    = var.paused ? 1 : 0
  rule     = aws_cloudwatch_event_rule.rds_started[0].name
  arn      = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:automation-definition/AWS-StopRdsInstance:$DEFAULT"
  role_arn = aws_iam_role.rds_autostop[0].arn
  input = jsonencode({
    InstanceId           = [aws_db_instance.main.identifier]
    AutomationAssumeRole = [aws_iam_role.rds_autostop[0].arn]
  })
}
