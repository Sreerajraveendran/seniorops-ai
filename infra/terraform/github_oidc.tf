# Keyless CI: GitHub Actions assumes these roles via OIDC. No long-lived AWS keys anywhere.

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.create_github_oidc_provider ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_openid_connect_provider" "github" {
  count = var.create_github_oidc_provider ? 0 : 1
  url   = "https://token.actions.githubusercontent.com"
}

locals {
  github_oidc_arn = var.create_github_oidc_provider ? aws_iam_openid_connect_provider.github[0].arn : data.aws_iam_openid_connect_provider.github[0].arn
}

locals {
  # GitHub's token subject. Newer tokens embed immutable IDs (owner@id/repo@id), so a deleted-and-recreated
  # repo with the same name can't inherit this AWS access. Falls back to the name-only form if IDs are unset.
  gh_owner   = split("/", var.github_repository)[0]
  gh_repo    = split("/", var.github_repository)[1]
  gh_subject = var.github_owner_id != "" && var.github_repo_id != "" ? "repo:${local.gh_owner}@${var.github_owner_id}/${local.gh_repo}@${var.github_repo_id}" : "repo:${var.github_repository}"
}

data "aws_iam_policy_document" "gha_trust" {
  for_each = {
    # PRs can only plan; deploys only from the protected environment of this repo.
    plan   = ["${local.gh_subject}:pull_request", "${local.gh_subject}:ref:refs/heads/main"]
    deploy = ["${local.gh_subject}:environment:${var.environment}"]
  }
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.github_oidc_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values   = each.value
    }
  }
}

# --- Terraform plan (read-only + state lock)
resource "aws_iam_role" "gha_plan" {
  name               = "${local.name}-gha-plan"
  assume_role_policy = data.aws_iam_policy_document.gha_trust["plan"].json
}

resource "aws_iam_role_policy_attachment" "gha_plan_readonly" {
  role       = aws_iam_role.gha_plan.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy" "gha_plan_state" {
  role = aws_iam_role.gha_plan.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = "arn:aws:s3:::${var.tf_state_bucket}" },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "arn:aws:s3:::${var.tf_state_bucket}/*"
      }
    ]
  })
}

# --- Deploy: push images + ECS deploys + terraform apply (environment-gated in GitHub)
resource "aws_iam_role" "gha_deploy" {
  name                 = "${local.name}-gha-deploy"
  assume_role_policy   = data.aws_iam_policy_document.gha_trust["deploy"].json
  max_session_duration = 3600
}

# Terraform apply needs broad rights; scope down with a permission boundary for your org.
resource "aws_iam_role_policy_attachment" "gha_deploy_admin" {
  role       = aws_iam_role.gha_deploy.name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}
