# BAROFIT Production Canary Activation

## Scope

Routine, Coach, Identity, Workout, Analytics and Report.

Gateway and Admin deployment canaries are outside
the current backend canary scope.

## Completed validation

- Helm rendering: PASS
- Semantic validation: 24/24
- Mock backend connectivity: 12/12
- Traffic validation: 30/30
- Measured HTTP requests: 9000
- Local rollback validation: 6/6
- Kubernetes server-side dry run: PASS
- ECR image availability: 6/6
- Activation candidate rendering: 6/6

## Activation candidates

These files are candidate Helm overrides only.
They are not automatically applied to production.

| Stage | Enabled canaries | User traffic |
| --- | --- | --- |
| 1 | Routine | 0% |
| 2 | Routine, Coach | 0% |
| 3 | + Identity | 0% |
| 4 | + Workout | 0% |
| 5 | + Analytics | 0% |
| 6 | + Report | 0% |

## Capacity blocker

Last measured eligible capacity:

- CPU: 715m
- Memory: 2025Mi
- Pod slots: 7

Additional canary requirements:

- CPU: 1100m
- Memory: 1265Mi
- Pod slots: 5

CPU request deficit: 385m.

Full simultaneous activation is blocked until
sufficient schedulable capacity is confirmed.

## Pre-activation requirements

1. Coordinate with the load-test owner.
2. Confirm AWS account and Kubernetes context.
3. Confirm Argo CD Synced and Healthy.
4. Refresh live image tags and ECR digests.
5. Verify current node scheduling capacity.
6. Verify database migration compatibility.
7. Verify JWT and secret configuration.
8. Verify duplicate background-job safety.
9. Verify service-to-service compatibility.
10. Obtain required GitHub PR approval.

## Activation procedure

- Activate canary workloads sequentially.
- Keep public user traffic at zero initially.
- Verify readiness and endpoint availability.
- Verify application startup and database access.
- Verify logs and monitoring.
- Stop if any readiness or capacity check fails.
- Introduce limited traffic only after approval.
- Observe error rate, latency and resource usage.
- Validate WebSocket and SSE separately.
- Do not route 100% production traffic to a single
  canary replica without capacity validation.

## Rollback

- Restore canary routing weight to zero.
- Verify stable service health.
- Revert activation through GitOps.
- Verify Argo CD Synced and Healthy.
- Preserve failure evidence.

## Limitations

Mock routing and server-side dry run do not prove
actual application runtime compatibility.

Production activation and runtime validation
remain pending.