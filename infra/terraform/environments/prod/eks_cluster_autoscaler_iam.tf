# Cluster Autoscaler가 barofit-prod-ng 노드그룹(ASG)을 자동 확장/축소하기 위한 최소 권한.
# 2026-12-02 노드 pod 슬롯 고갈 사고(여러 서비스 동시 롤링 중 노드그룹이 고정 4대라 스케줄링이
# 영구 교착된 사건) 재발 방지로 도입. Cluster Autoscaler 자체는 Helm으로 별도 설치(이 레포 코드
# 아님, infra/README.md 10번 참고).
#
# 읽기 전용 Describe* 계열은 Resource 제한이 의미 없어 전체 허용하고, 실제로 노드 수를 바꾸는
# SetDesiredCapacity/TerminateInstanceInAutoScalingGroup만 eks_node_group.tf에서 ASG(노드그룹)에
# 부여한 "k8s.io/cluster-autoscaler/barofit-prod" 태그 조건으로 제한한다 — 이 태그를 가진 ASG는
# barofit-prod-ng 하나뿐이라, 정확한 ASG 이름을 몰라도 사실상 그 하나로만 scope된다(AWS 공식
# auto-discovery 정책 패턴, Resource: "*" 전체 허용 대신 택함).
resource "aws_iam_policy" "cluster_autoscaler" {
  name        = "barofit-prod-cluster-autoscaler-policy"
  description = "Cluster Autoscaler가 barofit-prod-ng 노드그룹의 ASG를 확장/축소하기 위한 최소 권한"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "ClusterAutoscalerDescribe"
        Effect = "Allow"
        Action = [
          "autoscaling:DescribeAutoScalingGroups",
          "autoscaling:DescribeAutoScalingInstances",
          "autoscaling:DescribeLaunchConfigurations",
          "autoscaling:DescribeScalingActivities",
          "ec2:DescribeInstanceTypes",
          "ec2:DescribeLaunchTemplateVersions",
          "eks:DescribeNodegroup"
        ]
        Resource = "*"
      },
      {
        Sid    = "ClusterAutoscalerScale"
        Effect = "Allow"
        Action = [
          "autoscaling:SetDesiredCapacity",
          "autoscaling:TerminateInstanceInAutoScalingGroup"
        ]
        Resource = "*"
        Condition = {
          StringEquals = {
            "autoscaling:ResourceTag/k8s.io/cluster-autoscaler/barofit-prod" = "owned"
          }
        }
      }
    ]
  })
}

resource "aws_iam_role" "cluster_autoscaler" {
  name = "barofit-prod-cluster-autoscaler-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Principal = { Service = "pods.eks.amazonaws.com" }
        Action    = ["sts:AssumeRole", "sts:TagSession"]
      }
    ]
  })

  tags = local.common_tags
}

resource "aws_iam_role_policy_attachment" "cluster_autoscaler" {
  role       = aws_iam_role.cluster_autoscaler.name
  policy_arn = aws_iam_policy.cluster_autoscaler.arn
}

resource "aws_eks_pod_identity_association" "cluster_autoscaler" {
  cluster_name    = aws_eks_cluster.main.name
  namespace       = "kube-system"
  service_account = "cluster-autoscaler"
  role_arn        = aws_iam_role.cluster_autoscaler.arn

  depends_on = [
    aws_eks_addon.pod_identity_agent,
    aws_iam_role_policy_attachment.cluster_autoscaler
  ]

  tags = local.common_tags
}
