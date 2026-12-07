# ECS Fargate service: app container + ADOT metrics sidecar, behind the ALB, autoscaled on CPU.

resource "aws_ecs_cluster" "main" {
  name = local.name
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/ecs/${local.name}"
  retention_in_days = var.log_retention_days
}

# ----------------------------------------------------------------------------- IAM
data "aws_iam_policy_document" "ecs_tasks_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

# Execution role: used by ECS itself to pull the image, write logs and inject secrets.
resource "aws_iam_role" "execution" {
  name               = "${local.name}-ecs-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

resource "aws_iam_role_policy_attachment" "execution_managed" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "execution_secrets" {
  name = "secrets"
  role = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_secretsmanager_secret.app.arn, aws_secretsmanager_secret.data.arn]
      },
      {
        Effect   = "Allow"
        Action   = ["ssm:GetParameters"]
        Resource = [aws_ssm_parameter.adot_config.arn]
      }
    ]
  })
}

# Task role: what the running app (and sidecar) may do.
resource "aws_iam_role" "task" {
  name               = "${local.name}-ecs-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

resource "aws_iam_role_policy" "task" {
  name = "app"
  role = aws_iam_role.task.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Uploads"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${aws_s3_bucket.uploads.arn}/users/*"
      },
      {
        Sid      = "UploadsBucket"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = aws_s3_bucket.uploads.arn
      },
      {
        Sid      = "Metrics"
        Effect   = "Allow"
        Action   = ["aps:RemoteWrite"]
        Resource = aws_prometheus_workspace.main.arn
      }
    ]
  })
}

# ----------------------------------------------------------------------------- task definition
locals {
  app_environment = {
    LLM_PROVIDER              = var.llm_provider
    LLM_MODEL                 = var.llm_model
    LOG_LEVEL                 = "INFO"
    ACTIONS_EXECUTION_ENABLED = "false"
    FORWARDED_ALLOW_IPS       = "*" # trust X-Forwarded-For; only CloudFront -> ALB can reach tasks
    PUBLIC_BASE_URL           = "https://${var.app_domain}"
    SERVE_UI                  = "false" # the page is served from S3 by CloudFront (frontend.tf)
    COOKIE_SECURE             = "true"
    GOOGLE_CLIENT_ID          = var.google_client_id
    ADMIN_EMAILS              = var.admin_emails
    SIGNUP_ENABLED            = tostring(var.signup_enabled)
    DAILY_MESSAGE_LIMIT       = tostring(var.daily_message_limit)
    DB_HOST                   = aws_db_instance.main.address
    DB_PORT                   = tostring(aws_db_instance.main.port)
    DB_NAME                   = aws_db_instance.main.db_name
    DB_USER                   = aws_db_instance.main.username
    S3_BUCKET                 = aws_s3_bucket.uploads.id
    S3_REGION                 = var.region
  }
  app_secrets = concat(
    [for k in var.app_secret_keys : { name = k, valueFrom = "${aws_secretsmanager_secret.app.arn}:${k}::" }],
    [
      { name = "DB_PASSWORD", valueFrom = "${aws_secretsmanager_secret.data.arn}:DB_PASSWORD::" },
      { name = "REDIS_URL", valueFrom = "${aws_secretsmanager_secret.data.arn}:REDIS_URL::" },
    ]
  )
  log_options = {
    awslogs-group         = aws_cloudwatch_log_group.app.name
    awslogs-region        = var.region
    awslogs-stream-prefix = "ecs"
  }
}

resource "aws_ecs_task_definition" "app" {
  family                   = local.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.task_cpu
  memory                   = var.task_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = var.cpu_architecture
  }

  volume {
    name = "tmp" # writable scratch space; the root filesystem is read-only
  }

  container_definitions = jsonencode([
    {
      name                   = "app"
      image                  = var.image_uri
      essential              = true
      user                   = "10001"
      readonlyRootFilesystem = true
      portMappings           = [{ containerPort = 8000, protocol = "tcp" }]
      environment            = [for k, v in local.app_environment : { name = k, value = v } if v != ""]
      secrets                = local.app_secrets
      mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
      linuxParameters        = { initProcessEnabled = true, capabilities = { drop = ["ALL"] } }
      stopTimeout            = 35
      healthCheck = {
        command     = ["CMD", "python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=2).status==200 else 1)"]
        interval    = 30
        timeout     = 5
        retries     = 3
        startPeriod = 20
      }
      logConfiguration = { logDriver = "awslogs", options = local.log_options }
    },
    {
      name              = "adot"
      image             = "public.ecr.aws/aws-observability/aws-otel-collector:v0.50.0"
      essential         = false # metrics loss must never take the app down
      memoryReservation = 128
      secrets           = [{ name = "AOT_CONFIG_CONTENT", valueFrom = aws_ssm_parameter.adot_config.arn }]
      logConfiguration  = { logDriver = "awslogs", options = merge(local.log_options, { awslogs-stream-prefix = "adot" }) }
    }
  ])
}

# ----------------------------------------------------------------------------- service
resource "aws_ecs_service" "app" {
  name             = local.name
  cluster          = aws_ecs_cluster.main.id
  task_definition  = aws_ecs_task_definition.app.arn
  desired_count    = var.min_tasks
  launch_type      = "FARGATE"
  platform_version = "LATEST"

  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  health_check_grace_period_seconds  = 60
  enable_ecs_managed_tags            = true
  propagate_tags                     = "SERVICE"

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = local.task_subnets
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = !var.use_nat_gateway
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.app.arn
    container_name   = "app"
    container_port   = 8000
  }

  # CD deploys new task definitions; autoscaling owns the task count.
  lifecycle {
    ignore_changes = [task_definition, desired_count]
  }

  depends_on = [aws_lb_listener.https, aws_iam_role_policy.execution_secrets, aws_rds_instance_state.main]
}

# ----------------------------------------------------------------------------- autoscaling
resource "aws_appautoscaling_target" "app" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.app.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = var.paused ? 0 : var.min_tasks # paused: autoscaling drives the service to 0 tasks
  max_capacity       = var.paused ? 0 : var.max_tasks

  # On resume, start tasks only after Redis, its URL in the secret, and the ALB listener exist.
  depends_on = [aws_secretsmanager_secret_version.data, aws_lb_listener.https]
}

resource "aws_appautoscaling_policy" "cpu" {
  name               = "${local.name}-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.app.service_namespace
  resource_id        = aws_appautoscaling_target.app.resource_id
  scalable_dimension = aws_appautoscaling_target.app.scalable_dimension

  target_tracking_scaling_policy_configuration {
    target_value       = 70
    scale_in_cooldown  = 300
    scale_out_cooldown = 60
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
  }
}

# Office hours: run tasks Mon-Fri between office_hours_start and office_hours_end, 0 tasks otherwise
# (Friday evening's stop lasts until Monday morning). Fixed costs (ALB, NAT, RDS, Redis) still bill.
resource "aws_appautoscaling_scheduled_action" "stop" {
  count              = var.office_hours_schedule && !var.paused ? 1 : 0
  name               = "${local.name}-stop"
  service_namespace  = aws_appautoscaling_target.app.service_namespace
  resource_id        = aws_appautoscaling_target.app.resource_id
  scalable_dimension = aws_appautoscaling_target.app.scalable_dimension
  schedule           = "cron(0 ${var.office_hours_end} ? * MON-FRI *)"
  timezone           = var.schedule_timezone
  scalable_target_action {
    min_capacity = 0
    max_capacity = 0
  }
}

resource "aws_appautoscaling_scheduled_action" "start" {
  count              = var.office_hours_schedule && !var.paused ? 1 : 0
  name               = "${local.name}-start"
  service_namespace  = aws_appautoscaling_target.app.service_namespace
  resource_id        = aws_appautoscaling_target.app.resource_id
  scalable_dimension = aws_appautoscaling_target.app.scalable_dimension
  schedule           = "cron(0 ${var.office_hours_start} ? * MON-FRI *)"
  timezone           = var.schedule_timezone
  scalable_target_action {
    min_capacity = var.min_tasks
    max_capacity = var.max_tasks
  }
}
