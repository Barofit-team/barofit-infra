terraform {
  required_version = "= 1.15.9"
  required_providers {
    aws = { source = "hashicorp/aws", version = ">= 6.23.0, < 7.0.0" }
  }
  backend "s3" {
    bucket       = "barofit-dev-tfstate-373514675861-ap-northeast-2"
    key          = "operations/access.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }
}
provider "aws" {
  region              = "ap-northeast-2"
  allowed_account_ids = ["373514675861"]
}
variable "repository_id" { type = string }
variable "organization_id" { type = string }
locals {
  account = "373514675861"
  bucket  = "barofit-dev-tfstate-373514675861-ap-northeast-2"
  oidc    = "token.actions.githubusercontent.com"
  subject = "repo:Barofit-team@${var.organization_id}/barofit-infra@${var.repository_id}"
  roles = {
    verification_plan  = { suffix = "terraform-verification-plan", subjects = ["${local.subject}:pull_request", "${local.subject}:ref:refs/heads/main", "${local.subject}:ref:refs/heads/dev"], key = "operations/verification.tfstate", plan_prefix = "operations/plans/verification/*" }
    verification_apply = { suffix = "terraform-verification-apply", subjects = ["${local.subject}:environment:terraform-verification"], key = "operations/verification.tfstate", plan_prefix = "operations/plans/verification/*" }
    prod_plan          = { suffix = "terraform-prod-plan", subjects = ["${local.subject}:ref:refs/heads/main"], key = "prod/infra.tfstate", plan_prefix = "operations/plans/prod/*" }
  }
  log_arn = "arn:aws:logs:ap-northeast-2:${local.account}:log-group:/barofit/terraform/operations-verification"
}
data "aws_iam_openid_connect_provider" "github" {
  url = "https://${local.oidc}"
}
data "aws_iam_policy_document" "trust" {
  for_each = local.roles
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc}:sub"
      values   = each.value.subjects
    }
  }
}
resource "aws_iam_role" "operations" {
  for_each             = local.roles
  name                 = "barofit-github-${each.value.suffix}"
  assume_role_policy   = data.aws_iam_policy_document.trust[each.key].json
  max_session_duration = 3600
  tags                 = { Project = "barofit", ManagedBy = "terraform", Purpose = "bounded-terraform-operations" }
}
data "aws_iam_policy_document" "permissions" {
  for_each = local.roles
  statement {
    sid       = "ListOnlyStackStatePrefix"
    actions   = ["s3:ListBucket"]
    resources = ["arn:aws:s3:::${local.bucket}"]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["env:/", each.value.key, "${each.value.key}.tflock", each.value.plan_prefix, "operations/inputs/prod.tfvars.json"]
    }
  }
  statement {
    sid       = "ReadOnlyOwnState"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = ["arn:aws:s3:::${local.bucket}/${each.value.key}"]
  }
  statement {
    sid       = "NativeStateLock"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["arn:aws:s3:::${local.bucket}/${each.value.key}.tflock"]
  }
  statement {
    sid       = "PrivateVersionedPlan"
    actions   = each.key == "verification_apply" ? ["s3:GetObject", "s3:GetObjectVersion"] : ["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject"]
    resources = ["arn:aws:s3:::${local.bucket}/${each.value.plan_prefix}"]
  }
  dynamic "statement" {
    for_each = each.key == "verification_apply" ? [1] : []
    content {
      sid       = "WriteOnlyVerificationState"
      actions   = ["s3:PutObject"]
      resources = ["arn:aws:s3:::${local.bucket}/${each.value.key}"]
    }
  }
  statement {
    sid       = "InspectLogGroupMetadataOnly"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"]
  }
  statement {
    sid       = "ReadOnlyVerificationTags"
    actions   = ["logs:ListTagsForResource", "logs:ListTagsLogGroup"]
    resources = [local.log_arn, "${local.log_arn}:*"]
  }
  dynamic "statement" {
    for_each = each.key == "verification_apply" ? [1] : []
    content {
      sid       = "ChangeOnlyVerificationLogGroup"
      actions   = ["logs:CreateLogGroup", "logs:PutRetentionPolicy", "logs:TagResource", "logs:UntagResource", "logs:TagLogGroup", "logs:UntagLogGroup"]
      resources = [local.log_arn, "${local.log_arn}:*"]
    }
  }
  dynamic "statement" {
    for_each = each.key == "prod_plan" ? [1] : []
    content {
      sid       = "ReadReviewedPrivateInputs"
      actions   = ["s3:GetObject", "s3:GetObjectVersion"]
      resources = ["arn:aws:s3:::${local.bucket}/operations/inputs/prod.tfvars.json"]
    }
  }
}
resource "aws_iam_role_policy" "operations" {
  for_each = local.roles
  name     = "bounded-terraform-operations"
  role     = aws_iam_role.operations[each.key].id
  policy   = data.aws_iam_policy_document.permissions[each.key].json
}
# Metadata refresh only. No customer S3 objects, log events or Secrets Manager values.
data "aws_iam_policy_document" "prod_refresh" {
  statement {
    sid       = "InspectExistingAlertSecretMetadata"
    actions   = ["secretsmanager:DescribeSecret", "secretsmanager:GetResourcePolicy"]
    resources = ["arn:aws:secretsmanager:ap-northeast-2:373514675861:secret:barofit/prod/monitoring-discord-*"]
  }
  statement {
    sid       = "HeadExistingProfileBucket"
    actions   = ["s3:ListBucket"]
    resources = ["arn:aws:s3:::barofit-profile-images"]
  }
  statement {
    actions   = ["ec2:Describe*", "eks:Describe*", "eks:List*", "rds:Describe*", "rds:ListTagsForResource", "ecr:DescribeRepositories", "ecr:GetLifecyclePolicy", "ecr:ListTagsForResource", "route53:Get*", "route53:List*", "acm:DescribeCertificate", "acm:ListTagsForCertificate", "acm:ListCertificates", "iam:GetRole", "iam:GetRolePolicy", "iam:GetPolicy", "iam:GetPolicyVersion", "iam:GetOpenIDConnectProvider", "iam:GetInstanceProfile", "iam:ListAttachedRolePolicies", "iam:ListRolePolicies", "iam:ListInstanceProfilesForRole", "iam:ListRoleTags", "iam:ListPolicyTags", "iam:ListOpenIDConnectProviderTags", "cloudfront:GetDistribution", "cloudfront:ListTagsForResource", "cloudfront:GetOriginAccessControl", "sqs:GetQueueAttributes", "sqs:ListQueueTags", "events:DescribeRule", "events:ListTagsForResource", "events:ListTargetsByRule", "logs:ListTagsForResource", "lambda:GetFunction", "lambda:GetFunctionConfiguration", "lambda:GetPolicy", "lambda:ListVersionsByFunction", "lambda:ListTags"]
    resources = ["*"]
  }
  statement {
    actions   = ["s3:GetBucketLocation", "s3:GetBucketWebsite", "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration", "s3:GetBucketPublicAccessBlock", "s3:GetBucketPolicy", "s3:GetBucketTagging", "s3:GetBucketAcl", "s3:GetBucketCors", "s3:GetBucketObjectLockConfiguration"]
    resources = ["arn:aws:s3:::barofit-*"]
  }
}
resource "aws_iam_role_policy" "prod_refresh" {
  role   = aws_iam_role.operations["prod_plan"].id
  name   = "production-metadata-refresh-only"
  policy = data.aws_iam_policy_document.prod_refresh.json
}
output "roles" {
  value = { for k, v in aws_iam_role.operations : k => v.arn }
}

# This prefix is dedicated to saved plans; never expire production state versions.
resource "aws_s3_bucket_lifecycle_configuration" "private_plans" {
  bucket = local.bucket
  rule {
    id     = "expire-private-terraform-plans"
    status = "Enabled"
    filter { prefix = "operations/plans/" }
    expiration { days = 1 }
    noncurrent_version_expiration { noncurrent_days = 2 }
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
}
