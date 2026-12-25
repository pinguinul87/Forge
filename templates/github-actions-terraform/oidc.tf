terraform {
  required_version = ">= 1.5"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "repository" {
  description = "GitHub repository, as owner/name."
  type        = string
}

variable "state_bucket" {
  description = "Bucket with the Terraform state and the plan files."
  type        = string
}

locals {
  issuer = "token.actions.githubusercontent.com"
  # The plan role is for pull requests and the main branch, the apply role only for the approved environment.
  subjects = {
    plan  = ["repo:${var.repository}:pull_request", "repo:${var.repository}:ref:refs/heads/main"]
    apply = ["repo:${var.repository}:environment:production"]
  }
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://${local.issuer}"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "trust" {
  for_each = local.subjects

  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.issuer}:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.issuer}:sub"
      values   = each.value
    }
  }
}

resource "aws_iam_role" "terraform" {
  for_each = local.subjects

  name               = "github-terraform-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.trust[each.key].json
}

resource "aws_iam_role_policy_attachment" "plan_read" {
  role       = aws_iam_role.terraform["plan"].name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

data "aws_iam_policy_document" "store_plan" {
  statement {
    actions   = ["s3:PutObject"]
    resources = ["arn:aws:s3:::${var.state_bucket}/plans/*"]
  }
}

resource "aws_iam_role_policy" "store_plan" {
  name   = "store-plan"
  role   = aws_iam_role.terraform["plan"].id
  policy = data.aws_iam_policy_document.store_plan.json
}

output "role_arns" {
  description = "Values for the repository variables AWS_PLAN_ROLE and AWS_APPLY_ROLE."
  value       = { for name, role in aws_iam_role.terraform : name => role.arn }
}
