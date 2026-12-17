# infra — 로컬 minikube Helm 구성

`barofit-infra` 레포(폴리레포 분리 후)의 Helm 차트 디렉토리. 서비스 코드는 각자 독립 레포
(`barofit-identity` 등)에 있고, 이 레포엔 Helm 차트와 `integration-tests`, 검증 스크립트만 둔다.

이미지는 각 서비스 레포(`barofit-identity` 등)에서 개별적으로 빌드/푸시한다(루트의
`scripts/build-and-push.sh`는 모노레포 시절 단일 Dockerfile+`ARG SERVICE_NAME` 분기 빌드용이라
분리 후에는 더 이상 쓰지 않음 — 각 서비스 레포 자신의 Dockerfile로 빌드).

```
infra/
├─ charts/          서비스별 독립 Helm 차트 (identity, routine, workout, analytics, report, gateway)
└─ umbrella/        6개 차트를 한 번에 설치하기 위한 편의용 umbrella 차트 (의존 결합 아님)
```

## 0. 사전 준비

- minikube, helm, kubectl, docker 설치
- Docker Hub 계정으로 `docker login` 1회 수행 (이 디렉토리의 어떤 파일에도 자격증명을 넣지 않음)
- 기존 `./keys/jwt-jwks.json`, `./keys/jwt-private.pem`, `.env` 가 로컬에 준비되어 있을 것
  (없다면 `./scripts/generate-jwt-keys.sh` 로 JWT 키를 먼저 생성)

## 1. minikube 시작 + 네임스페이스

```bash
minikube start --cpus=4 --memory=8192
kubectl create namespace barofit
```

## 2. RDS 초기화 + 시크릿 생성 (helm install 전 선행, 차트에는 값이 없음)

먼저 마스터 계정으로 `infra/sql/rds-init.sql`을 1회 실행해 서비스별 계정/스키마를 만든다(파일 상단 사용법 참고).
RDS는 `publicly_accessible=false`라 VPC 내부(EKS 파드 등)에서 실행해야 한다.

```bash
# 1) JWT 키
kubectl -n barofit create secret generic barofit-jwt-keys \
  --from-file=jwt-jwks.json=./keys/jwt-jwks.json \
  --from-file=jwt-private.pem=./keys/jwt-private.pem

# 2) DB 자격증명 — 서비스별 RDS 계정 (infra/sql/rds-init.sql 로 만든 계정, 각자 자기 스키마만 접근)
#    DB는 로컬 postgres 없이 AWS RDS(barofit-prod-postgres)만 사용한다.
for svc in identity routine workout analytics report; do
  kubectl -n barofit create secret generic ${svc}-db-credentials \
    --from-literal=DB_USERNAME=${svc}_user \
    --from-literal=DB_PASSWORD="<${svc}_user 비밀번호>"
done

# 3) identity 전용 (.env 값 재사용, 비어 있는 값은 빈 문자열로)
kubectl -n barofit create secret generic identity-app-secrets \
  --from-literal=JWT_CURRENT_KID="" \
  --from-literal=GOOGLE_CLIENT_IDS="" \
  --from-literal=GOOGLE_WEB_CLIENT_ID="" \
  --from-literal=GOOGLE_CLIENT_SECRET="" \
  --from-literal=KAKAO_APP_KEYS="" \
  --from-literal=KAKAO_REST_API_KEY="" \
  --from-literal=KAKAO_CLIENT_SECRET="" \
  --from-literal=SOCIAL_REDIRECT_URIS="http://localhost:8081" \
  --from-literal=PROFILE_IMAGE_STORAGE="temporary" \
  --from-literal=PROFILE_IMAGE_PUBLIC_BASE_URL="https://temp-storage.barofit.invalid" \
  --from-literal=PROFILE_IMAGE_S3_BUCKET="" \
  --from-literal=PROFILE_IMAGE_S3_REGION=""

# 4) workout 전용
kubectl -n barofit create secret generic workout-app-secrets \
  --from-literal=ELEVENLABS_API_KEY="" \
  --from-literal=ELEVENLABS_VOICE_ID="" \
  --from-literal=OPENAI_API_KEY=""

# 5) workout <-> analytics 내부 토큰 (한 번만 생성, 양쪽이 같은 Secret을 참조)
kubectl -n barofit create secret generic barofit-analytics-internal-token \
  --from-literal=ANALYTICS_INTERNAL_TOKEN="$(openssl rand -hex 32)"
```

## 3. 이미지 빌드 & 푸시 (Docker Hub, public)

```bash
DOCKERHUB_USER=<hub-user> ./scripts/build-and-push.sh
```

출력된 `helm upgrade --install ...` 커맨드를 그대로 복사해서 4단계에 사용한다(TAG와 repository가 자동으로 채워져 나옴).

## 4. umbrella 차트로 전체 설치

```bash
helm dependency update infra/umbrella
helm upgrade --install barofit infra/umbrella -n barofit \
  --set global.imageTag=<TAG> \
  --set identity.image.repository=docker.io/<hub-user>/barofit-identity \
  --set routine.image.repository=docker.io/<hub-user>/barofit-routine \
  --set workout.image.repository=docker.io/<hub-user>/barofit-workout \
  --set analytics.image.repository=docker.io/<hub-user>/barofit-analytics \
  --set report.image.repository=docker.io/<hub-user>/barofit-report
```

개별 서비스만 다시 설치/디버깅하고 싶으면 umbrella 없이 해당 차트만 단독으로도 설치 가능
(차트 간 템플릿 의존성이 없음):

```bash
helm upgrade --install identity-service infra/charts/identity -n barofit \
  --set image.repository=docker.io/<hub-user>/barofit-identity --set image.tag=<TAG>
```

## 5. 상태 확인

```bash
kubectl -n barofit get pods -w
kubectl -n barofit logs deploy/identity-service   | grep "Flyway migrated schema"
kubectl -n barofit logs deploy/analytics-service  | grep "Flyway migrated schema 'analytics'"
kubectl -n barofit exec -it deploy/identity-service -- cat /app/secrets/jwt-jwks.json
```

문제가 있으면 `kubectl -n barofit describe pod <name>`으로 RDS 접속(보안그룹·Secret)이나
probe 실패 여부를 먼저 확인한다.

## 6. 게이트웨이 통신 확인

```bash
minikube service gateway -n barofit --url
GW_URL=$(minikube service gateway -n barofit --url)

curl $GW_URL/health
curl $GW_URL/identity/actuator/health
curl $GW_URL/workout/actuator/health
curl $GW_URL/analytics/actuator/health
curl $GW_URL/report/actuator/health

# 라우팅 경유 실제 API 호출 확인
curl $GW_URL/api/v1/exercises

# 서비스 간 내부 호출 로그 확인
kubectl -n barofit logs deploy/routine-service | grep -i identity
```

## 7. HTTP E2E 테스트 (integration-tests)

`integration-tests` 모듈은 Spring 컨텍스트나 Testcontainers 없이, 위 6번처럼 게이트웨이를 실제
HTTP로 호출해서 배포된 환경 전체를 검증한다 (각 서비스 자신의 단위·통합 테스트는 각 서비스 레포에
있다 — `docs/TESTING.md` 참고). minikube service 터널을 띄워둔 채로 그 URL을 넘긴다.

```bash
# 터널은 떠 있는 동안 포그라운드를 차지하므로 별도 터미널에서:
minikube service gateway -n barofit --url
# 위에서 나온 URL(예: http://127.0.0.1:12345)을 아래에 넘긴다

cd integration-tests
./gradlew test -Dbarofit.e2e.gateway-url=http://127.0.0.1:12345
```

인증 토큰은 `./keys/jwt-private.pem`(위 2단계에서 Secret으로 올린 바로 그 키)으로 직접 서명한다 —
따로 로그인할 필요 없다. 키 위치가 다르면 `-Dbarofit.e2e.keys-dir=<경로>`로 지정한다 (기본값
`../keys`).

전부 정상이면 Phase 1(모노레포 내 구축) + Phase 3(폴리레포 분리 후 재배포 검증)까지 완료다.

## 8. (prod 전용) External Secrets Operator — AWS Secrets Manager 연동

minikube에는 적용되지 않는다(AWS 접근 불필요). `barofit-prod` EKS 클러스터에서만 사용한다.

ESO는 서드파티 Helm 차트라 이 레포에 코드로 두지 않고, 1회성 운영 명령으로 직접 설치한다. IAM
정책/역할/Pod Identity Association은 `infra/terraform/environments/prod/eso_iam.tf`에서 관리한다.

```bash
helm repo add external-secrets https://charts.external-secrets.io
helm repo update external-secrets
helm install external-secrets external-secrets/external-secrets \
  --kube-context <barofit-prod kubeconfig context> \
  -n external-secrets --create-namespace \
  --version 2.15.0 \
  --set serviceAccount.name=external-secrets
```

`serviceAccount.name=external-secrets`를 명시적으로 고정해 `eso_iam.tf`의
`aws_eks_pod_identity_association`과 이름이 정확히 일치하도록 한다.

설치 후 `infra/eso/`의 매니페스트를 순서대로 apply한다(ArgoCD로 묶는 건 GitOps 담당 팀원의 몫 —
여기서는 매니페스트만 준비·직접 적용):

```bash
kubectl apply -f infra/eso/cluster-secret-store.yaml
kubectl apply -f infra/eso/external-secret-jwt-keys.yaml
kubectl apply -f infra/eso/external-secret-workout.yaml
kubectl apply -f infra/eso/external-secret-analytics-token.yaml
kubectl apply -f infra/eso/external-secret-identity.yaml
kubectl apply -f infra/eso/external-secret-identity-db.yaml
kubectl apply -f infra/eso/external-secret-routine-db.yaml
kubectl apply -f infra/eso/external-secret-workout-db.yaml
kubectl apply -f infra/eso/external-secret-analytics-db.yaml
kubectl apply -f infra/eso/external-secret-report-db.yaml
```

`kubectl get externalsecret -n barofit`로 전부 `SecretSynced`인지 확인한다.

**postgres(`{svc}-db-credentials` 5개)도 ESO로 관리된다**(`barofit/prod/{identity,routine,workout,
analytics,report}-db`). Secrets Manager에 새 값을 등록할 땐, 그 값이 실제 RDS 계정 비밀번호와
일치해야 한다 — 다르면 ESO가 K8s Secret을 갱신한 순간부터 해당 서비스가 RDS 로그인에 실패한다.
새 비밀번호로 바꾸고 싶으면 반드시 **같은 값으로 실제 RDS 계정도 같이 교체**한다(VPC 내부에서만
접속 가능하므로 임시 Pod로 마스터 계정 접속 후 `ALTER ROLE <svc>_user PASSWORD '...'` 실행 →
Secrets Manager 값 갱신 → `kubectl get externalsecret -n barofit`으로 재동기화 확인, 순서로).

## 9. (prod 전용) EKS API Public Access CIDR 관리

로컬에서 `kubectl`/`helm`으로 `barofit-prod` EKS API에 접근하려면 접속 IP가
`eks_public_access_cidrs`(`infra/terraform/environments/prod/eks_variables.tf`)에 등록돼 있어야 한다.
IAM 인증(EKS Access Entry)은 이와 별개로 필요하다.

**관리 원칙**

- 이 레포는 공개 저장소다. **실제 IP 목록은 Git에 올리지 않는다.** 값은 로컬 `terraform.tfvars`
  (gitignore 대상)로 주입하고, 형식은 `terraform.tfvars.example`을 참고한다.
- **최신 CIDR 목록의 원본은 팀 내부 비공개 채널**이다. 목록을 바꾼 사람은 apply 직후 그곳에 갱신된 전체
  목록을 공유한다.
- Terraform은 이 변수를 목록 전체로 덮어쓴다. 오래된 로컬 tfvars로 apply하면 다른 팀원의 IP가 **삭제**되므로,
  변경 전 항상 실제 값을 먼저 확인한다.

```bash
aws eks describe-cluster --name barofit-prod --region ap-northeast-2 \
  --query 'cluster.resourcesVpcConfig.publicAccessCidrs' --output json
```

**IP 추가 절차**

1. 위 명령으로 현재 목록을 확인하고, 비공개 채널의 목록과 일치하는지 대조한다.
2. **기존 항목을 모두 유지한 채** 신규 IP를 `/32`로 추가한다(`0.0.0.0/0`은 validation으로 거부됨).
3. `terraform plan`으로 `aws_eks_cluster.main`의 `public_access_cidrs`에 추가 항목만 있는지, 다른 리소스
   변경이 없는지 확인한다. `-out`으로 plan을 저장하고, 검토한 그 plan 파일로만 `terraform apply`한다.
   (plan 파일에는 민감 정보가 들어갈 수 있으므로 레포 밖 임시 디렉터리에 두고 적용 후 삭제한다.)
4. 적용 후 `describe-cluster`로 반영을 확인하고, 갱신된 전체 목록을 비공개 채널에 공유한다.

**`-target` 사용에 대해**

`-target=aws_eks_cluster.main`은 **접근 복구 같은 예외 상황에서만** 쓴다. 이 경우에도 먼저 `-target` 없이
전체 plan을 실행해 대상 외 리소스에 의도치 않은 변경이 없는지 확인한 뒤 사용한다. 일상적인 변경은
`-target` 없이 진행한다.

> 참고: `-target` 없는 전체 plan에서 `aws_iam_role.lbc`의 `assume_role_policy`가 `(known after apply)`로
> 표시될 수 있다. 정책 문서가 `aws_eks_cluster.main.arn`을 참조해 클러스터 변경이 있을 때 읽기가 apply
> 시점으로 미뤄지기 때문이며, 정책 내용이 바뀌는 것은 아니다.

## 10. (prod 전용) Karpenter (노드 오토스케일링)

기존 Cluster Autoscaler + 고정 5대 Managed Node Group 구성을 대체해 도입한다.
시스템 애드온(Karpenter 컨트롤러, CoreDNS, LBC, ESO, Istiod 등)은 소규모 Managed Node Group
(`barofit-prod-ng`, `min=2 / desired=2 / max=3`)에서 고정 운영하고, 앱 워크로드는 Karpenter
`NodePool`(`default`, On-Demand + Spot 혼합, `t3`/`m6i`/`c6i`/`c6a`/`r6i`/`r6a`, Consolidation 활성)이 수요에 따라
자동 프로비저닝·통합한다.

관련 코드 위치:
- Terraform (IAM, Pod Identity, EKS Access Entry, SQS 중단 큐, EventBridge 규칙, discovery 태그):
  - `infra/terraform/environments/prod/eks_karpenter.tf`
  - `infra/terraform/environments/prod/karpenter_outputs.tf`
  - `infra/terraform/environments/prod/network.tf` (`private_app` 서브넷 `karpenter.sh/discovery` 태그)
  - `infra/terraform/environments/prod/eks_node_group.tf` (시스템 전용 MNG 2~3대, `node-role=system`)
- Kubernetes / Helm 매니페스트:
  - `infra/karpenter/values.yaml` (Helm values — `kube-system/karpenter`, 시스템 MNG 고정 배치)
  - `infra/karpenter/ec2nodeclass.yaml` (`EC2NodeClass/default`, AL2023, 30Gi gp3 암호화, IMDSv2)
  - `infra/karpenter/nodepool.yaml` (`NodePool/default`, Spot + On-Demand, Consolidation)

### 10-1. 선행 작업 (1회성)

1. **EC2 Spot Service-Linked Role 확인** (계정에 없을 때만 1회 생성):
```bash
aws iam get-role --role-name AWSServiceRoleForEC2Spot >/dev/null 2>&1 || \
  aws iam create-service-linked-role --aws-service-name spot.amazonaws.com
```

2. **Terraform 적용**:
```bash
cd infra/terraform/environments/prod
terraform plan
terraform apply
```

3. **기존 Cluster Autoscaler 제거** (기존에 설치돼 있었다면):
```bash
helm uninstall cluster-autoscaler -n kube-system --kube-context <barofit-prod kubeconfig context>
```

### 10-2. Karpenter 설치 및 NodePool 적용

```bash
export KARPENTER_VERSION="1.15.5"
helm upgrade --install karpenter oci://public.ecr.aws/karpenter/karpenter \
  --kube-context <barofit-prod kubeconfig context> \
  --version "${KARPENTER_VERSION}" \
  --namespace kube-system \
  -f infra/karpenter/values.yaml \
  --wait

kubectl --context <barofit-prod kubeconfig context> apply \
  -f infra/karpenter/ec2nodeclass.yaml \
  -f infra/karpenter/nodepool.yaml
```

`infra/karpenter/values.yaml`에서 `serviceAccount.name: karpenter`를 명시적으로 고정해
`eks_karpenter.tf`의 `aws_eks_pod_identity_association`(namespace `kube-system`,
service account `karpenter`)과 이름이 정확히 일치하도록 한다.

### 10-3. business-hours Lambda(`infra/scheduling/`)와의 관계

- **아침 시작 (08:30 KST)**: RDS를 먼저 기동하고 `available`을 확인한 뒤 시스템 MNG(`barofit-prod-ng`)를
  `StartMinSize=2` / `StartDesiredSize=2`로 복구한다. 시스템 노드가 올라오면 Karpenter 컨트롤러가
  기동되어 Pending 상태의 앱 워크로드에 맞춰 필요한 노드를 자동 프로비저닝한다.
- **저녁 중지 (19:00 KST)**: 시스템 MNG를 먼저 0으로 축소하고 업데이트 완료(`Successful`)를 기다린 뒤
  (Karpenter 컨트롤러가 종료되어 노드 재프로비저닝 레이스를 차단), `eks:eks-cluster-name=barofit-prod`와
  `karpenter.sh/nodepool` 태그가 붙은 Karpenter EC2 인스턴스를 종료하고 마지막으로 RDS를 중지한다.
- **시작 노드 수 변경**: 운영값은 CloudFormation 스택 `barofit-business-hours`의 `StartMinSize`/
  `StartDesiredSize`(저장소 기준 2/2)가 정한다. Terraform의 min/desired는 신규 생성용 기본값이라 바꿔도 운영에
  반영되지 않는다.

> 참고:
> - Lambda 코드·환경변수를 콘솔에서 직접 바꾸지 않는다. `handler.py`와 템플릿의 `ZipFile`을 같이 고치고
>   `python3 -m unittest discover -s infra/scheduling/tests`로 확인한다.
> - PR을 merge해도 운영에 자동 반영되지 않는다. change set을 만들어 `Function`과 `FunctionRole` 변경 내용을
>   확인한 뒤 실행한다. 기존 스택은 이전 파라미터 값을 유지할 수 있으므로 `StartMinSize=2`,
>   `StartDesiredSize=2`를 명시해 업데이트한다.

### 10-4. 설치 후 확인

```bash
kubectl get pods -n kube-system -l app.kubernetes.io/name=karpenter
kubectl get ec2nodeclass,nodepool,nodeclaim
kubectl logs -n kube-system -l app.kubernetes.io/name=karpenter --tail=50
```
Pending 워크로드가 생겼을 때 `NodeClaim`이 자동 생성되어 노드가 프로비저닝되고, 여유가 생기면
Consolidation으로 자동 축소되는지 확인한다.

## 11. (prod 전용) Istio Service Mesh

서비스 간 통신 암호화(mTLS), 서비스 신원 기반 접근 제어, 호출 관계 관측을 위해 도입한다. ALB와 Nginx
게이트웨이는 그대로 두고, Sidecar 방식으로 일부 서비스부터 편입한다.

이 절은 Control Plane(`istio-base`, `istiod`) 설치를 다룬다. 설치만으로는 기존 서비스에 Sidecar가 들어가지
않는다. Istio CNI, Ingress Gateway, Ambient는 사용하지 않는다.

Sidecar는 네임스페이스 라벨이 아니라 각 서비스 차트의 Pod 라벨(`sidecar.istio.io/inject: "true"`)로 하나씩
넣는다. 적용 대상은 `analytics-service`(stable 2개)와 `workout-service`(stable 2개, canary 1개)로, 최소 replica
기준 5개다. 빼려면 해당 차트 변경을 Git에서 되돌린다.

ESO/Cluster Autoscaler와 동일하게 서드파티 차트는 이 레포에 두지 않고 Helm CLI로 직접 설치한다(ArgoCD 관리
대상 아님). 설정은 `infra/istio/istiod-values.yaml`에서 관리하고, 값을 바꿀 때는 Git에 먼저 반영한 뒤 같은
파일로 `helm upgrade`한다.

| 항목 | 값 |
|---|---|
| Istio / 차트 버전 | 1.31.5 (`base`, `istiod`) |
| 차트 저장소 | `https://blob.istio.io/istio-release/charts` |
| 네임스페이스 | `istio-system` |
| istiod | replica 1, HPA 없음, requests 200m/512Mi |

### 설치 전 확인

하나라도 충족하지 못하면 설치하지 않는다.

- 진행 중인 부하 테스트가 없고, 테스트 Pod가 정리됐으며 HPA가 최소 replica로 돌아왔는지
- 다음 부하 테스트 전에 설치와 검증을 끝낼 시간이 있는지
- AWS 계정, EKS ARN, endpoint, kube context가 모두 `barofit-prod`를 가리키는지
- `istio-system` 네임스페이스와 Istio CRD가 아직 없는지
- 한 노드에 Pod 슬롯 1개, CPU 200m, Memory 512Mi가 남아 있고, 설치 후에도 HPA 확장 여유가 있는지
- 여유가 부족하면 Cluster Autoscaler가 노드를 추가해 비용이 늘 수 있다. 이 비용이 승인됐는지
- MemoryPressure, OOMKilled, Pending Pod가 없고 ArgoCD `barofit-prod`가 Synced/Healthy인지
- 다음 업무시간 정지 예약(임시 예약 포함) 전에 설치와 검증을 끝낼 시간이 있는지

```bash
CTX=<barofit-prod kubeconfig context>

aws sts get-caller-identity --query Account --output text
aws eks describe-cluster --name barofit-prod --region ap-northeast-2 \
  --query 'cluster.[arn,endpoint]' --output text
# 위 endpoint와 같아야 한다
kubectl config view --minify --context "$CTX" -o jsonpath='{.clusters[0].cluster.server}{"\n"}'

kubectl --context "$CTX" get ns istio-system               # NotFound여야 한다
kubectl --context "$CTX" get crd -o name | grep 'istio.io' # 출력이 없어야 한다
kubectl --context "$CTX" get ns --show-labels              # istio-injection, istio.io/rev 라벨이 없어야 한다
kubectl --context "$CTX" describe nodes | grep -E '^Name:|MemoryPressure|Non-terminated Pods|^  (cpu|memory) '
kubectl --context "$CTX" get pods -A -o wide
kubectl --context "$CTX" get hpa -n barofit
kubectl --context "$CTX" get applications.argoproj.io -n argocd
```

설치 직전의 `get pods -A -o wide` 출력은 설치 후 비교를 위해 보관한다.

### 차트 준비

```bash
CHARTS=~/.local/share/barofit-istio/charts
mkdir -p "$CHARTS"
helm pull base --repo https://blob.istio.io/istio-release/charts --version 1.31.5 -d "$CHARTS"
helm pull istiod --repo https://blob.istio.io/istio-release/charts --version 1.31.5 -d "$CHARTS"
shasum -a 256 "$CHARTS"/*.tgz
```

체크섬이 아래와 다르면 설치하지 않는다.

```
c007a453afd2c2740b01b794f22230802f7e1fb7cd8e9d312753ef8f06e0324a  base-1.31.5.tgz
62246fcdea1ed2b16fccde999d926f76d12d69f630dfed08aa2c7f24710325b4  istiod-1.31.5.tgz
```

### 설치

레포 루트에서 순서대로 실행한다. 1)이 실패하면 2)로 넘어가지 않는다.

```bash
# 1) CRD
helm install istio-base "$CHARTS/base-1.31.5.tgz" \
  --kube-context "$CTX" \
  -n istio-system --create-namespace \
  --set defaultRevision=default \
  --wait

# 2) istiod
helm install istiod "$CHARTS/istiod-1.31.5.tgz" \
  --kube-context "$CTX" \
  -n istio-system \
  -f infra/istio/istiod-values.yaml \
  --wait --timeout 5m
```

### 설치 후 확인

```bash
# 릴리스 2개가 deployed, CRD는 15개
helm list --kube-context "$CTX" -n istio-system
kubectl --context "$CTX" get crd -o name | grep -c 'istio.io'

# istiod 1/1, 재시작 0, 버전 1.31.5
kubectl --context "$CTX" -n istio-system get deploy,pods,endpointslices -o wide
istioctl version --context "$CTX"
kubectl --context "$CTX" -n istio-system logs deploy/istiod --tail=50

# 시작 직후 몇 초간의 'webhook is not ready, retry' 오류는 정상이다. 계속되면 중단한다
# Webhook 인증서가 채워졌는지(0보다 커야 한다)
kubectl --context "$CTX" get mutatingwebhookconfiguration istio-sidecar-injector \
  -o jsonpath='{.webhooks[0].clientConfig.caBundle}' | wc -c
kubectl --context "$CTX" get validatingwebhookconfiguration \
  istiod-default-validator istio-validator-istio-system

# 기존 서비스 영향: 설치 전 출력과 비교해 재생성·재시작된 Pod가 없어야 한다
kubectl --context "$CTX" get pods -A -o wide
kubectl --context "$CTX" get pods -A --field-selector=status.phase=Pending
kubectl --context "$CTX" top nodes
```

`barofit` 네임스페이스에는 `istio-injection`, `istio.io/rev` 라벨을 붙이지 않는다. 라벨이 있으면 이후 생성되는
모든 Pod가 주입 대상이 되고, 주입 대상 Pod는 istiod가 없으면 생성되지 않는다(`failurePolicy: Fail`). 서비스
편입은 별도 작업으로 진행한다.

### 중단과 롤백

다음 중 하나라도 발생하면 중단하고 롤백한다.

- istiod가 5분 안에 Ready가 되지 않거나 재시작한다
- 기존 서비스 Pod가 재시작되거나 Pending이 된다. 5xx가 늘거나 기존 메트릭 수집이 끊긴다
- 노드가 승인한 수보다 늘어난다
- 부하 테스트가 시작된다

**Sidecar가 주입된 Pod가 하나도 없을 때만** 아래 순서로 제거한다. 있으면 먼저 주입을 해제하고 해당 Pod를
다시 만들어야 한다.

```bash
# 출력이 없어야 한다
kubectl --context "$CTX" get pods -A \
  -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name} {.spec.initContainers[*].name} {.spec.containers[*].name}{"\n"}{end}' \
  | grep istio-proxy

helm uninstall istiod --kube-context "$CTX" -n istio-system --wait
helm uninstall istio-base --kube-context "$CTX" -n istio-system --wait

# Webhook이 남지 않았는지 확인(출력이 없어야 한다)
kubectl --context "$CTX" get mutatingwebhookconfiguration,validatingwebhookconfiguration -o name | grep -i istio
```

CRD는 `helm uninstall` 후에도 남는다(`helm.sh/resource-policy: keep`). CRD를 지우면 클러스터의 Istio 정책이 모두
삭제되므로, CRD와 `istio-system` 네임스페이스 삭제는 별도 승인을 받고 진행한다.

`istio-system`의 CA Secret(`istio-ca-secret`)과 모든 네임스페이스의 `istio-ca-root-cert` ConfigMap도 남는다. 기존
서비스는 이를 사용하지 않으며, 남은 상태에서 다시 설치할 수 있다(Minikube에서 확인).

**야간 정지와의 관계**: 노드가 0대가 되면 istiod도 내려가고, 아침에 노드와 함께 다시 시작한다. Sidecar를 주입한
서비스가 없는 동안에는 기존 서비스에 영향이 없다.
