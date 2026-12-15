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

## 10. (prod 전용) Cluster Autoscaler

2026-12-02 노드 pod 슬롯 고갈 사고(여러 서비스가 동시에 롤링되며 노드그룹이 고정 4대라 스케줄링이
영구 교착된 사건) 재발 방지로 도입. IAM 정책/역할/Pod Identity Association은
`infra/terraform/environments/prod/eks_cluster_autoscaler_iam.tf`에서 관리하고, 노드그룹
`max_size`(4→6)와 auto-discovery 태그(`k8s.io/cluster-autoscaler/enabled`,
`k8s.io/cluster-autoscaler/barofit-prod`)는 `eks_node_group.tf`에 반영돼 있다. ESO/LBC와 동일하게
컨트롤러 자체는 이 레포에 코드로 두지 않고 1회성 운영 명령으로 설치한다.

```bash
helm repo add autoscaler https://kubernetes.github.io/autoscaler
helm repo update autoscaler
helm install cluster-autoscaler autoscaler/cluster-autoscaler \
  --kube-context <barofit-prod kubeconfig context> \
  -n kube-system \
  --set autoDiscovery.clusterName=barofit-prod \
  --set awsRegion=ap-northeast-2 \
  --set rbac.serviceAccount.name=cluster-autoscaler \
  --set rbac.serviceAccount.create=true \
  --set extraArgs.balance-similar-node-groups=true \
  --set extraArgs.skip-nodes-with-system-pods=false
```

`rbac.serviceAccount.name=cluster-autoscaler`를 명시적으로 고정해
`eks_cluster_autoscaler_iam.tf`의 `aws_eks_pod_identity_association`(namespace `kube-system`,
service account `cluster-autoscaler`)과 이름이 정확히 일치하도록 한다.

**business-hours Lambda(`infra/scheduling/`)와의 관계**: 이 Lambda는 매일 아침 min/desired만
`max(기존값, START_*)`로 올리고 저녁엔 무조건 0으로 내린다 — `max_size`는 건드리지 않으며, Terraform의
`ignore_changes`도 min/desired에만 걸려 있어 둘 다 Cluster Autoscaler의 `max_size` 상향과 충돌하지
않는다. Cluster Autoscaler는 ASG의 `min_size`(5) 아래로는 스케일다운하지 않으므로, 업무시간에는
5대로 유지되다가 롤링 배포 등으로 Pending이 생길 때만 최대 6대까지 늘고 여유가 생기면 다시 5대로
돌아간다.

**시작 노드 수 변경**: 운영값은 CloudFormation 스택 `barofit-business-hours`의 `StartMinSize`/
`StartDesiredSize`(저장소 기준 5/5)가 정한다. Terraform의 min/desired는 신규 생성용 기본값이라 바꿔도 운영에
반영되지 않는다.

- Lambda 코드·환경변수를 콘솔에서 직접 바꾸지 않는다. `handler.py`와 템플릿의 `ZipFile`을 같이 고치고
  `python3 -m unittest discover -s infra/scheduling/tests`로 확인한다.
- PR을 merge해도 운영에 자동 반영되지 않는다. change set을 만들어 `Function`만 교체 없이 변경되는지
  확인한 뒤 실행한다. 스케줄이나 IAM Role이 포함되면 중단한다.
- 기존 스택은 이전 파라미터 값을 유지할 수 있으므로 `StartMinSize`/`StartDesiredSize`를 직접 지정한다.

**설치 후 확인**:
```bash
kubectl get pods -n kube-system -l app.kubernetes.io/name=cluster-autoscaler
kubectl logs -n kube-system deploy/cluster-autoscaler-aws-cluster-autoscaler | tail -50
```
`kubectl -n kube-system logs`에서 `Scale-up: setting group ... size to N` 로그가 찍히는지, 의도적으로
Pending을 유발했을 때(예: 레플리카 일시 과다 확장) 노드가 자동으로 늘고 여유가 생기면 다시 줄어드는지로
동작을 검증한다.
