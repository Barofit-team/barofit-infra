############################################
# Karpenter Spot Interruption & Rebalance Discord Alert
# - 기존 EventBridge 규칙(spot_interruption, instance_rebalance)에 Lambda 타깃 추가
# - 기존 Secrets Manager(barofit/prod/monitoring-discord)의 Discord Webhook 재사용
############################################

locals {
  karpenter_spot_alert_name      = "${local.name_prefix}-karpenter-spot-alert"
  karpenter_spot_alert_rule_keys = toset(["spot_interruption", "instance_rebalance"])
  karpenter_discord_secret_name  = "barofit/prod/monitoring-discord"
}

data "aws_secretsmanager_secret" "karpenter_monitoring_discord" {
  name = local.karpenter_discord_secret_name
}

data "archive_file" "karpenter_spot_alert" {
  type        = "zip"
  source_file = "${path.module}/../../../karpenter/spot-alert/handler.py"
  output_path = "${path.module}/.terraform/karpenter-spot-alert.zip"
}

resource "aws_cloudwatch_log_group" "karpenter_spot_alert" {
  name              = "/aws/lambda/${local.karpenter_spot_alert_name}"
  retention_in_days = 14

  tags = local.common_tags
}

data "aws_iam_policy_document" "karpenter_spot_alert_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "karpenter_spot_alert" {
  name               = "${local.karpenter_spot_alert_name}-role"
  assume_role_policy = data.aws_iam_policy_document.karpenter_spot_alert_assume.json

  tags = local.common_tags
}

data "aws_iam_policy_document" "karpenter_spot_alert" {
  statement {
    sid    = "CloudWatchLogs"
    effect = "Allow"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents"
    ]
    resources = [
      "${aws_cloudwatch_log_group.karpenter_spot_alert.arn}:*"
    ]
  }

  statement {
    sid    = "DescribeSpotInstanceMetadata"
    effect = "Allow"
    actions = [
      "ec2:DescribeInstances"
    ]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [local.region]
    }
  }

  statement {
    sid    = "ReadDiscordWebhookSecret"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue"
    ]
    resources = [
      data.aws_secretsmanager_secret.karpenter_monitoring_discord.arn
    ]
  }
}

resource "aws_iam_policy" "karpenter_spot_alert" {
  name        = "${local.karpenter_spot_alert_name}-policy"
  description = "Least-privilege IAM policy for Karpenter Spot interruption Discord alert Lambda"
  policy      = data.aws_iam_policy_document.karpenter_spot_alert.json

  tags = local.common_tags
}

resource "aws_iam_role_policy_attachment" "karpenter_spot_alert" {
  role       = aws_iam_role.karpenter_spot_alert.name
  policy_arn = aws_iam_policy.karpenter_spot_alert.arn
}

resource "aws_lambda_function" "karpenter_spot_alert" {
  function_name    = local.karpenter_spot_alert_name
  role             = aws_iam_role.karpenter_spot_alert.arn
  runtime          = "python3.13"
  handler          = "handler.handler"
  filename         = data.archive_file.karpenter_spot_alert.output_path
  source_code_hash = data.archive_file.karpenter_spot_alert.output_base64sha256
  timeout          = 15
  memory_size      = 128

  environment {
    variables = {
      CLUSTER_NAME      = local.karpenter_cluster_name
      DISCORD_SECRET_ID = data.aws_secretsmanager_secret.karpenter_monitoring_discord.name
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.karpenter_spot_alert,
    aws_iam_role_policy_attachment.karpenter_spot_alert
  ]

  tags = local.common_tags
}

resource "aws_cloudwatch_event_target" "karpenter_spot_alert" {
  for_each = local.karpenter_spot_alert_rule_keys

  rule      = aws_cloudwatch_event_rule.karpenter_interruption[each.key].name
  target_id = "KarpenterSpotAlertDiscordLambda"
  arn       = aws_lambda_function.karpenter_spot_alert.arn
}

resource "aws_lambda_permission" "karpenter_spot_alert" {
  for_each = local.karpenter_spot_alert_rule_keys

  statement_id  = "AllowEventBridge-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.karpenter_spot_alert.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.karpenter_interruption[each.key].arn
}
