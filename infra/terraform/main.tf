locals {
  name = "seniorops-${var.environment}"
  azs  = slice(data.aws_availability_zones.available.names, 0, 3)

  # Pause mode: resources that bill by the hour are created only while running.
  running = var.paused ? 0 : 1

  # Without a NAT gateway (cheap dev), tasks run in public subnets with a public IP; their security
  # group still only accepts traffic from the ALB. Databases always stay in private subnets.
  task_subnets = var.use_nat_gateway ? module.vpc.private_subnets : module.vpc.public_subnets
}

data "aws_availability_zones" "available" {
  state = "available"
  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

data "aws_caller_identity" "current" {}

# ----------------------------------------------------------------------------- network
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 6.0"

  name = local.name
  cidr = var.vpc_cidr
  azs  = local.azs

  private_subnets = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 4, i)]
  public_subnets  = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 8, 48 + i)]

  enable_nat_gateway     = var.use_nat_gateway
  single_nat_gateway     = var.single_nat_gateway
  one_nat_gateway_per_az = var.use_nat_gateway && !var.single_nat_gateway

  enable_dns_hostnames = true
  enable_dns_support   = true

  enable_flow_log                      = true
  create_flow_log_cloudwatch_iam_role  = true
  create_flow_log_cloudwatch_log_group = true
  flow_log_max_aggregation_interval    = 600
}

# Free gateway endpoint: S3 traffic (ECR layers, uploads) skips the NAT gateway -> lower data cost.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = concat(module.vpc.private_route_table_ids, module.vpc.public_route_table_ids)
}

# ----------------------------------------------------------------------------- registry
# Images are tagged by git SHA and deployed by digest.
resource "aws_ecr_repository" "app" {
  name                 = "seniorops-ai"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # study project: `terraform destroy` removes images too

  image_scanning_configuration {
    scan_on_push = true
  }
  encryption_configuration {
    encryption_type = "KMS"
  }
}

resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Expire untagged images after 7 days"
        selection    = { tagStatus = "untagged", countType = "sinceImagePushed", countUnit = "days", countNumber = 7 }
        action       = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Keep last 20 images"
        selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 20 }
        action       = { type = "expire" }
      }
    ]
  })
}

# ----------------------------------------------------------------------------- app secrets
# Values you set out-of-band (never in Terraform state), one JSON key per name in var.app_secret_keys:
#   aws secretsmanager put-secret-value --secret-id seniorops/<env>/app --secret-string \
#     '{"GROQ_API_KEY":"...","JUDGE_API_KEY":"...","APP_SECRET_KEY":"...","GOOGLE_CLIENT_SECRET":"..."}'
resource "aws_secretsmanager_secret" "app" {
  name                    = "seniorops/${var.environment}/app"
  description             = "SeniorOps LLM API keys, session signing key, Google OAuth client secret"
  recovery_window_in_days = 7
}
