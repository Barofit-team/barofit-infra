# IR-274: HPA / VPA AutoScaler

## Verified on 2026-12-15

- Existing CPU-based HPA: 7 services.
- VPA version: 1.8.1.
- VPA Recommender: deployed and operational.
- Report Service VPA: Off (recommendation only).
- Isolated automatic VPA test: Recreate mode.
- Test replicas: 2.
- Memory request: 32Mi to 128Mi.
- Memory limit: unchanged at 192Mi.
- Automatically replaced pods: 2/2.
- VPA eviction events: observed.
- Cluster Autoscaler: worker nodes increased from 4 to 5.
- Temporary automatic VPA resources: removed.
- Production deployments after cleanup: 15/15 Ready.

## GitOps

A separate Argo CD Application manifest is provided under gitops/.
Application registration and synchronization require team review.

## Safety and limitations

Production automatic VPA is not enabled.
The automatic test used an isolated namespace and scoped webhook.
Temporary TLS credentials must not be committed.
Automatic pruning and self-healing are not enabled in the proposed
Argo CD Application.

The automatic test manifests are not production deployment manifests.
They require test TLS and webhook configuration before execution.

Production VPA activation requires capacity, resource policy,
certificate lifecycle, RBAC and disruption policy review.

The proposed GitOps Application requires project permission,
resource ownership and CRD ordering validation before synchronization.
