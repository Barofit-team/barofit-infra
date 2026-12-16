output "karpenter_node_role_name" {
  description = "Karpenter EC2NodeClass spec.role에 지정할 노드 IAM Role 이름"
  value       = aws_iam_role.karpenter_node.name
}

output "karpenter_node_role_arn" {
  description = "Karpenter 노드 IAM Role ARN"
  value       = aws_iam_role.karpenter_node.arn
}

output "karpenter_controller_role_arn" {
  description = "Karpenter 컨트롤러 Pod Identity IAM Role ARN"
  value       = aws_iam_role.karpenter_controller.arn
}

output "karpenter_interruption_queue_name" {
  description = "Karpenter Helm settings.interruptionQueue에 지정할 SQS 큐 이름"
  value       = aws_sqs_queue.karpenter_interruption.name
}
