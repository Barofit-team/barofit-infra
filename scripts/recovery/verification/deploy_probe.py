import hashlib
import json
import os
import pathlib
import secrets
import subprocess
import urllib.request

import argparse

_parser = argparse.ArgumentParser()
_parser.add_argument("--workdir", required=True)
_parser.add_argument("--kubeconfig", required=True)
_arguments = _parser.parse_args()

ROOT = pathlib.Path(_arguments.workdir)
PRIVATE = ROOT / "private"
PRIVATE.mkdir(parents=True, exist_ok=True)
PRIVATE.chmod(0o700)
NS = "barofit-recovery-verification"
K = ["kubectl", "--kubeconfig", _arguments.kubeconfig, "--request-timeout=30s"]
manifest = json.loads((ROOT / "run.json").read_text())
existing = subprocess.run(
    K + ["get", "namespace", NS, "--ignore-not-found", "-o", "json"],
    text=True,
    capture_output=True,
    check=True,
).stdout
if existing.strip():
    assert (
        json.loads(existing)["metadata"]["labels"].get("barofit.cloud/recovery-run")
        == manifest["run"]
    ), "Namespace belongs to a different or unowned rehearsal"
credentials = PRIVATE / "verification-credentials.json"
if credentials.exists():
    values = json.loads(credentials.read_text())
else:
    values = {
        "masterPassword": secrets.token_hex(32),
        "appPassword": secrets.token_hex(32),
    }
    fd = os.open(credentials, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(values, stream)
with urllib.request.urlopen(
    "https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem", timeout=30
) as response:
    ca = response.read().decode()
(ROOT / "ca-download-proof.json").write_text(
    json.dumps(
        {
            "url": "https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem",
            "sha256": hashlib.sha256(ca.encode()).hexdigest(),
        }
    )
)
with urllib.request.urlopen(
    "https://api.barofit.cloud/.well-known/jwks.json", timeout=20
) as response:
    public_jwks = response.read().decode()
assert all("d" not in key for key in json.loads(public_jwks)["keys"])
resources = [
    {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": NS,
            "labels": {
                "barofit.cloud/purpose": "recovery-rehearsal",
                "istio-injection": "disabled",
                "barofit.cloud/recovery-run": manifest["run"],
            },
        },
    },
    {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "recovery-verification-credentials", "namespace": NS},
        "type": "Opaque",
        "stringData": values,
    },
    {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "recovery-public-trust", "namespace": NS},
        "data": {"global-bundle.pem": ca, "jwt-jwks.json": public_jwks},
    },
    {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "recovery-isolate", "namespace": NS},
        "spec": {
            "podSelector": {},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [],
            "egress": [
                {
                    "to": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {
                                    "kubernetes.io/metadata.name": "kube-system"
                                }
                            },
                            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                        }
                    ],
                    "ports": [
                        {"port": 53, "protocol": "TCP"},
                        {"port": 53, "protocol": "UDP"},
                    ],
                }
            ],
        },
    },
    {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "recovery-sql-verifier", "namespace": NS},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": "recovery-sql-verifier"}},
            "template": {
                "metadata": {
                    "labels": {"app": "recovery-sql-verifier"},
                    "annotations": {"sidecar.istio.io/inject": "false"},
                },
                "spec": {
                    "automountServiceAccountToken": False,
                    "terminationGracePeriodSeconds": 1,
                    "containers": [
                        {
                            "name": "psql",
                            "image": "postgres:17.7-alpine@sha256:bb377b7239d2774ac8cc76f481596ce96c5a6b5e9d141f6d0a0ee371a6e7c0f2",
                            "command": ["sleep", "3600"],
                            "env": [
                                {"name": "PGDATABASE", "value": "barofit"},
                                {
                                    "name": "PGUSER",
                                    "value": manifest.get(
                                        "sourceMasterUsername", "postgres"
                                    ),
                                },
                                {"name": "PGSSLMODE", "value": "verify-full"},
                                {
                                    "name": "PGSSLROOTCERT",
                                    "value": "/trust/global-bundle.pem",
                                },
                                {
                                    "name": "PGPASSWORD",
                                    "valueFrom": {
                                        "secretKeyRef": {
                                            "name": "recovery-verification-credentials",
                                            "key": "masterPassword",
                                        }
                                    },
                                },
                            ],
                            "resources": {
                                "requests": {"cpu": "10m", "memory": "32Mi"},
                                "limits": {"cpu": "200m", "memory": "128Mi"},
                            },
                            "securityContext": {
                                "runAsUser": 10001,
                                "runAsNonRoot": True,
                                "readOnlyRootFilesystem": True,
                                "allowPrivilegeEscalation": False,
                                "capabilities": {"drop": ["ALL"]},
                            },
                            "volumeMounts": [
                                {
                                    "name": "trust",
                                    "mountPath": "/trust",
                                    "readOnly": True,
                                },
                                {"name": "tmp", "mountPath": "/tmp"},
                            ],
                        }
                    ],
                    "volumes": [
                        {
                            "name": "trust",
                            "configMap": {"name": "recovery-public-trust"},
                        },
                        {"name": "tmp", "emptyDir": {"sizeLimit": "16Mi"}},
                    ],
                },
            },
        },
    },
]
process = subprocess.run(
    K + ["apply", "-f", "-"],
    input=json.dumps({"apiVersion": "v1", "kind": "List", "items": resources}),
    text=True,
    capture_output=True,
    timeout=90,
)
if process.returncode:
    raise SystemExit("Verification setup failed; sensitive input is not printed")
print(
    "Isolated SQL verifier and disposable verification credentials prepared; no production credentials read"
)
