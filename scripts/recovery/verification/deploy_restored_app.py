import datetime
import json
import pathlib
import subprocess

import argparse

_parser = argparse.ArgumentParser()
_parser.add_argument("--workdir", required=True)
_parser.add_argument("--kubeconfig", required=True)
_arguments = _parser.parse_args()

ROOT = pathlib.Path(_arguments.workdir)
NS = "barofit-recovery-verification"
K = ["kubectl", "--kubeconfig", _arguments.kubeconfig, "--request-timeout=30s"]
setup = json.loads((ROOT / "connection-setup.json").read_text())
manifest = json.loads((ROOT / "run.json").read_text())
role = json.loads((ROOT / "readonly-app-role.json").read_text())["role"]
if not (ROOT / "routine-source-deployment.json").exists():
    raw = subprocess.check_output(
        K + ["get", "deployment", "routine-service", "-n", "barofit", "-o", "json"]
    )
    (ROOT / "routine-source-deployment.json").write_bytes(raw)
source = json.loads((ROOT / "routine-source-deployment.json").read_text())
source_image = next(
    c["image"]
    for c in source["spec"]["template"]["spec"]["containers"]
    if c["name"] == "routine"
)
source_pods = json.loads(
    subprocess.check_output(
        K
        + [
            "get",
            "pods",
            "-n",
            "barofit",
            "-l",
            "app.kubernetes.io/name=routine-service",
            "-o",
            "json",
        ]
    )
)["items"]
image_id = next(
    c["imageID"]
    for pod in source_pods
    for c in pod["status"].get("containerStatuses", [])
    if c["name"] == "routine" and c["ready"]
)
image = image_id.removeprefix("docker-pullable://")
assert "@sha256:" in image
url = (
    "jdbc:postgresql://"
    + setup["endpoint"]
    + ":5432/barofit?currentSchema=routine&sslmode=verify-full&sslrootcert=/trust/global-bundle.pem"
)
env = {
    "DB_URL": url,
    "SPRING_DATASOURCE_URL": url,
    "DB_USERNAME": role,
    "JWT_PUBLIC_JWKS_PATH": "/trust/jwt-jwks.json",
    "ROUTINE_PORT": "8080",
    "SPRING_FLYWAY_ENABLED": "false",
    "SPRING_SQL_INIT_MODE": "never",
    "SPRING_JPA_HIBERNATE_DDL_AUTO": "validate",
    "SPRING_JPA_PROPERTIES_HIBERNATE_DEFAULT_SCHEMA": "routine",
    "SPRING_DATASOURCE_HIKARI_MAXIMUMPOOLSIZE": "2",
    "SPRING_DATASOURCE_HIKARI_MINIMUMIDLE": "1",
    "SPRING_DATASOURCE_HIKARI_READONLY": "true",
    "MANAGEMENT_SERVER_PORT": "9091",
    "MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE": "health",
    "MANAGEMENT_ENDPOINT_HEALTH_SHOWDETAILS": "always",
    "IDENTITY_BASE_URL": "http://unavailable.invalid",
    "WORKOUT_BASE_URL": "http://unavailable.invalid",
    "JAVA_TOOL_OPTIONS": "-XX:MaxRAMPercentage=33 -XX:+UseSerialGC -XX:MaxMetaspaceSize=208m -Xss512k",
    "OTEL_TRACES_EXPORTER": "none",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
}
container = {
    "name": "routine",
    "image": image,
    "command": ["java", "org.springframework.boot.loader.launch.JarLauncher"],
    "env": [{"name": key, "value": value} for key, value in env.items()]
    + [
        {
            "name": "DB_PASSWORD",
            "valueFrom": {
                "secretKeyRef": {
                    "name": "recovery-verification-credentials",
                    "key": "appPassword",
                }
            },
        }
    ],
    "ports": [
        {"name": "http", "containerPort": 8080},
        {"name": "health", "containerPort": 9091},
    ],
    "resources": {
        "requests": {"cpu": "150m", "memory": "384Mi"},
        "limits": {"cpu": "1", "memory": "640Mi"},
    },
    "securityContext": {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "runAsUser": 1001,
        "runAsGroup": 1001,
        "runAsNonRoot": True,
        "capabilities": {"drop": ["ALL"]},
    },
    "startupProbe": {
        "httpGet": {"path": "/actuator/health", "port": 9091},
        "periodSeconds": 5,
        "timeoutSeconds": 3,
        "failureThreshold": 120,
    },
    "readinessProbe": {
        "httpGet": {"path": "/actuator/health", "port": 9091},
        "periodSeconds": 5,
        "timeoutSeconds": 3,
    },
    "volumeMounts": [
        {"name": "trust", "mountPath": "/trust", "readOnly": True},
        {"name": "tmp", "mountPath": "/tmp"},
    ],
}
label = {"app": "recovery-routine-app"}
deploy = {
    "apiVersion": "apps/v1",
    "kind": "Deployment",
    "metadata": {"name": "recovery-routine-app", "namespace": NS},
    "spec": {
        "replicas": 1,
        "selector": {"matchLabels": label},
        "template": {
            "metadata": {
                "labels": label,
                "annotations": {"sidecar.istio.io/inject": "false"},
            },
            "spec": {
                "automountServiceAccountToken": False,
                "terminationGracePeriodSeconds": 5,
                "containers": [container],
                "volumes": [
                    {"name": "trust", "configMap": {"name": "recovery-public-trust"}},
                    {"name": "tmp", "emptyDir": {"sizeLimit": "64Mi"}},
                ],
            },
        },
    },
}
policy = {
    "apiVersion": "networking.k8s.io/v1",
    "kind": "NetworkPolicy",
    "metadata": {"name": "recovery-verifier-to-app", "namespace": NS},
    "spec": {
        "podSelector": {"matchLabels": label},
        "policyTypes": ["Ingress"],
        "ingress": [
            {
                "from": [
                    {"podSelector": {"matchLabels": {"app": "recovery-sql-verifier"}}}
                ],
                "ports": [
                    {"port": 8080, "protocol": "TCP"},
                    {"port": 9091, "protocol": "TCP"},
                ],
            }
        ],
    },
}
client = {
    "apiVersion": "networking.k8s.io/v1",
    "kind": "NetworkPolicy",
    "metadata": {"name": "recovery-verifier-egress-app", "namespace": NS},
    "spec": {
        "podSelector": {"matchLabels": {"app": "recovery-sql-verifier"}},
        "policyTypes": ["Egress"],
        "egress": [
            {
                "to": [{"podSelector": {"matchLabels": label}}],
                "ports": [
                    {"port": 8080, "protocol": "TCP"},
                    {"port": 9091, "protocol": "TCP"},
                ],
            }
        ],
    },
}
p = subprocess.run(
    K + ["apply", "-f", "-"],
    input=json.dumps(
        {"apiVersion": "v1", "kind": "List", "items": [deploy, policy, client]}
    ),
    text=True,
    capture_output=True,
    timeout=60,
)
assert p.returncode == 0, "Failed to deploy isolated recovered application"
(ROOT / "app-deploy.json").write_text(
    json.dumps(
        {
            "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "sourceImageTag": source_image,
            "sameRunningProductionImageDigest": image,
            "newReadonlyRole": role,
            "flywayEnabled": False,
            "sqlInitMode": "never",
            "dbReadOnly": True,
            "publicIngressCreated": False,
        },
        indent=2,
    )
)
print(
    "Recovered Routine app created with a new read-only role, pinned production image and no public ingress"
)
