# Phase 03 - EKS Canary and GitOps Validation

## Scope
- Actual Routine application images.
- Isolated EKS namespace and internal ClusterIP gateway.
- No changes to the existing production gateway.
- No public user traffic.
- Dedicated approved test database and JWT configuration required.

## Traffic stages
- Baseline: canaryWeight 0
- Initial canary: canaryWeight 10
- Extended canary: canaryWeight 50
- Promotion: canaryWeight 100
- Abort: canaryWeight 0

Traffic selection is probabilistic, not an exact request count.

## Proposed promotion criteria
- Stable and canary deployments are Ready.
- HTTP 5xx rate below 1%.
- P95 latency within 20% of stable baseline.
- Approved application smoke tests pass.
- No new container restarts.
- Observe each stage for at least five minutes.

## Proposed abort criteria
- Readiness failure or repeated restarts.
- HTTP 5xx rate at or above 1%.
- P95 latency exceeds stable baseline by 20%.
- Application smoke test fails.

## GitOps rollback
Commit one approved values change per deployment stage.
Use rollback.ps1 to prepare a Git Revert commit.
Review and push only after team approval.
Argo CD then synchronizes the reverted configuration.

## Prerequisites
- Team approval and sufficient EKS capacity.
- Compatible immutable application image versions.
- Dedicated test database and existing namespace secrets.
- Approved values-eks.yaml and deployment branch.
- Helm validation and Argo CD Project approval.

The example Application is not intended for direct deployment.
Promotion criteria require team approval.