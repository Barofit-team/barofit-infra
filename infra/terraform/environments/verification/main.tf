terraform {
  required_version = "= 1.15.9"
  required_providers {
    aws = { source = "hashicorp/aws", version = ">= 6.23.0, < 7.0.0" }
  }
  backend "s3" {
    bucket       = "barofit-dev-tfstate-373514675861-ap-northeast-2"
    key          = "operations/verification.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }
}
provider "aws" {
  region              = "ap-northeast-2"
  allowed_account_ids = ["373514675861"]
  default_tags {
    tags = { Project = "barofit", Environment = "verification", ManagedBy = "terraform" }
  }
}
# Empty operational canary: no log ingestion, database or production traffic.
resource "aws_cloudwatch_log_group" "verification" {
  name              = "/barofit/terraform/operations-verification"
  retention_in_days = 7
  tags = {
    Purpose           = "terraform-plan-approval-drift-rehearsal"
    VerificationState = "approved"
  }
  lifecycle { prevent_destroy = true }
}
