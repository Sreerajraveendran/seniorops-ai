# Postgres (system of record), Valkey/Redis (cache), S3 (uploads), and the secret holding their
# generated credentials. Passwords are generated here, so they live in Terraform state: keep the
# state bucket encrypted and access-restricted (it is: see envs/*.backend.hcl).

# ----------------------------------------------------------------------------- Postgres
resource "random_password" "db" {
  length  = 32
  special = false # avoids URL-encoding surprises in connection strings
}

resource "aws_db_subnet_group" "main" {
  name       = local.name
  subnet_ids = module.vpc.private_subnets
}

resource "aws_db_parameter_group" "main" {
  name   = "${local.name}-pg17"
  family = "postgres17"

  parameter {
    name         = "rds.force_ssl"
    value        = "1"
    apply_method = "pending-reboot" # static parameter; AWS records it this way (avoids a permanent plan diff)
  }
  parameter {
    name  = "log_min_duration_statement"
    value = "1000" # log queries slower than 1s
  }
}

resource "aws_db_instance" "main" {
  identifier     = local.name
  engine         = "postgres"
  engine_version = "17"
  instance_class = var.db_instance_class

  db_name  = "seniorops"
  username = "seniorops"
  password = random_password.db.result
  port     = 5432

  allocated_storage     = var.db_allocated_storage
  max_allocated_storage = var.db_storage_autoscaling ? var.db_allocated_storage * 5 : null
  storage_type          = "gp3"
  storage_encrypted     = true

  multi_az               = var.db_multi_az
  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.db.id]
  parameter_group_name   = aws_db_parameter_group.main.name
  publicly_accessible    = false

  backup_retention_period             = var.db_backup_retention_days
  backup_window                       = "19:00-20:00"         # UTC
  maintenance_window                  = "sun:20:30-sun:21:30" # UTC
  copy_tags_to_snapshot               = true
  auto_minor_version_upgrade          = true
  performance_insights_enabled        = true
  iam_database_authentication_enabled = true # allows IAM login too; the app still uses the password
  enabled_cloudwatch_logs_exports     = ["postgresql"]

  # Study project: `terraform destroy` removes the DB without a snapshot. Snapshot first if you need the data:
  #   aws rds create-db-snapshot --db-instance-identifier seniorops-dev --db-snapshot-identifier seniorops-keep
  deletion_protection = false
  skip_final_snapshot = true
  apply_immediately   = true
}

# Stopped while paused: only storage bills (~$2.30/month). AWS restarts a stopped instance after 7 days;
# rds_autostop.tf stops it again.
#
# Why not aws_rds_instance_state: with provider 6.75 it failed both ways on resume (once waited without
# calling StartDBInstance; once called it after the instance was already starting). This step runs the
# AWS CLI only when `paused` changes, and ignores "already in that state" errors. Commands avoid shell
# operators so they run the same in PowerShell/cmd (local) and bash (GitHub runners).
resource "terraform_data" "rds_power" {
  triggers_replace = [var.paused] # re-runs only when pausing or resuming (and on first create)

  provisioner "local-exec" {
    command    = "aws rds ${var.paused ? "stop" : "start"}-db-instance --region ${var.region} --db-instance-identifier ${aws_db_instance.main.identifier} --output text --query DBInstance.DBInstanceStatus"
    on_failure = continue # e.g. InvalidDBInstanceState: already stopped/started
  }
  provisioner "local-exec" {
    # Resuming waits until the database accepts connections; pausing just reports the status.
    command = var.paused ? "aws rds describe-db-instances --region ${var.region} --db-instance-identifier ${aws_db_instance.main.identifier} --output text --query DBInstances[0].DBInstanceStatus" : "aws rds wait db-instance-available --region ${var.region} --db-instance-identifier ${aws_db_instance.main.identifier}"
  }
}

# Drop the old resources from state only; destroying them would not change the database anyway.
removed {
  from = aws_rds_instance_state.main
  lifecycle {
    destroy = false
  }
}

removed {
  from = terraform_data.rds_start
  lifecycle {
    destroy = false
  }
}

# ----------------------------------------------------------------------------- Valkey (Redis-compatible cache)
resource "random_password" "redis" {
  length  = 40
  special = false # ElastiCache AUTH tokens disallow some symbols
}

resource "aws_elasticache_subnet_group" "main" {
  name       = local.name
  subnet_ids = module.vpc.private_subnets
}

# Deleted while paused: it is only a cache, and the app rebuilds history from Postgres.
resource "aws_elasticache_replication_group" "main" {
  count                = local.running
  replication_group_id = local.name
  description          = "SeniorOps cache: model history, rate limits, pending approvals"
  engine               = "valkey"
  engine_version       = "8.0"
  node_type            = var.redis_node_type
  port                 = 6379

  num_cache_clusters         = 1 + var.redis_replicas
  automatic_failover_enabled = var.redis_replicas > 0
  multi_az_enabled           = var.redis_replicas > 0

  subnet_group_name  = aws_elasticache_subnet_group.main.name
  security_group_ids = [aws_security_group.redis.id]

  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  auth_token                 = random_password.redis.result

  snapshot_retention_limit   = 0 # cache only: everything durable is in Postgres
  maintenance_window         = "sun:21:30-sun:22:30"
  auto_minor_version_upgrade = true
  apply_immediately          = true
}

# ----------------------------------------------------------------------------- generated credentials
resource "aws_secretsmanager_secret" "data" {
  name                    = "seniorops/${var.environment}/data"
  description             = "Terraform-managed Postgres password and Redis URL"
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret_version" "data" {
  secret_id = aws_secretsmanager_secret.data.id
  secret_string = jsonencode({
    DB_PASSWORD = random_password.db.result
    REDIS_URL   = var.paused ? "" : "rediss://:${random_password.redis.result}@${aws_elasticache_replication_group.main[0].primary_endpoint_address}:6379/0"
  })
}

# ----------------------------------------------------------------------------- S3: uploads
resource "aws_s3_bucket" "uploads" {
  bucket        = "${local.name}-uploads-${data.aws_caller_identity.current.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "uploads" {
  bucket                  = aws_s3_bucket.uploads.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "uploads" {
  bucket = aws_s3_bucket.uploads.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "uploads" {
  bucket = aws_s3_bucket.uploads.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "uploads" {
  bucket = aws_s3_bucket.uploads.id
  versioning_configuration {
    status = "Enabled" # old versions expire after 30 days (lifecycle rule below)
  }
}

resource "aws_s3_bucket_notification" "uploads" {
  bucket      = aws_s3_bucket.uploads.id
  eventbridge = true # free: object events available in EventBridge for future automation
}

resource "aws_s3_bucket_lifecycle_configuration" "uploads" {
  bucket = aws_s3_bucket.uploads.id
  rule {
    id     = "abort-incomplete-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
  rule {
    id     = "expire-deleted-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}

resource "aws_s3_bucket_policy" "uploads" {
  bucket = aws_s3_bucket.uploads.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.uploads.arn, "${aws_s3_bucket.uploads.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.uploads]
}
