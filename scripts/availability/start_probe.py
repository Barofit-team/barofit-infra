#!/usr/bin/env python3
"""Run authenticated read/WS-only traffic inside EKS with a private Secret fixture."""
import argparse, json, pathlib, subprocess

p = argparse.ArgumentParser()
p.add_argument("--kubeconfig", required=True)
p.add_argument("--fixture", type=pathlib.Path, required=True)
p.add_argument("--phase", required=True)
p.add_argument("--seconds", type=int, default=180)
p.add_argument("--exclude-node", required=True)
p.add_argument("--generator-node")
a = p.parse_args()
if not 60 <= a.seconds <= 600:
    raise SystemExit("Probe must be bounded to60..600seconds")
if a.fixture.stat().st_mode & 0o077:
    raise SystemExit("Fixture must be mode0600")
f = json.loads(a.fixture.read_text())
assert f.get("testAccount") is True and f.get("createdByThisTest") is True
if not __import__("re").fullmatch("[a-z][a-z0-9-]{0,35}", a.phase):
    raise SystemExit("Invalid phase name")
name = "availability-" + a.phase
ns = "barofit-security-verification"
meta = {
    "name": name,
    "namespace": ns,
    "labels": {"barofit.io/purpose": "availability-verification"},
}
script = (pathlib.Path(__file__).parent / "probe.js").read_text()
objects = [
    {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": meta,
        "data": {"probe.js": script},
    },
    {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": meta,
        "type": "Opaque",
        "stringData": {
            "fixture.json": json.dumps(
                {k: f[k] for k in ["testAccount", "accessToken", "userId", "sessionId"]}
            )
        },
    },
]
container = {
    "name": "probe",
    "image": "grafana/k6:2.2.0@sha256:9bd01d6941fca969cb61bb57d2da5ee9b385fe2aa8881df3798c196564d6ace6",
    "command": [
        "sh",
        "-c",
        'k6 run --out json=/results/metrics.json --console-output /results/events.log /scripts/probe.js; code=$?; echo "$code" > /results/exit-code; touch /results/done; sleep 600',
    ],
    "env": [
        {"name": "DURATION_SECONDS", "value": str(a.seconds)},
        {"name": "RUN_ID", "value": name},
        {"name": "PHASE", "value": a.phase},
        {"name": "K6_NO_USAGE_REPORT", "value": "true"},
    ],
    "resources": {
        "requests": {"cpu": "100m", "memory": "128Mi"},
        "limits": {"cpu": "750m", "memory": "384Mi"},
    },
    "securityContext": {
        "allowPrivilegeEscalation": False,
        "privileged": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    },
    "volumeMounts": [
        {"name": "scripts", "mountPath": "/scripts", "readOnly": True},
        {"name": "credentials", "mountPath": "/credentials", "readOnly": True},
        {"name": "results", "mountPath": "/results"},
        {"name": "tmp", "mountPath": "/tmp"},
    ],
}
pod = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": meta,
    "spec": {
        "restartPolicy": "Never",
        "activeDeadlineSeconds": a.seconds + 650,
        "automountServiceAccountToken": False,
        "securityContext": {"runAsUser": 12345, "runAsGroup": 12345, "fsGroup": 12345},
        "affinity": {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {
                            "matchExpressions": [
                                {
                                    "key": "kubernetes.io/hostname",
                                    "operator": "In" if a.generator_node else "NotIn",
                                    "values": [a.generator_node]
                                    if a.generator_node
                                    else [a.exclude_node],
                                }
                            ]
                        }
                    ]
                }
            }
        },
        "containers": [container],
        "volumes": [
            {"name": "scripts", "configMap": {"name": name}},
            {
                "name": "credentials",
                "secret": {"secretName": name, "defaultMode": 0o440},
            },
            {"name": "results", "emptyDir": {}},
            {"name": "tmp", "emptyDir": {}},
        ],
    },
}
objects.append(pod)
for obj in objects:
    r = subprocess.run(
        ["kubectl", "--kubeconfig", a.kubeconfig, "apply", "-f", "-"],
        input=json.dumps(obj),
        text=True,
        capture_output=True,
    )
    if r.returncode:
        raise RuntimeError(r.stderr)
print(
    json.dumps(
        {
            "pod": name,
            "namespace": ns,
            "seconds": a.seconds,
            "httpRate": 10,
            "websocketClients": 8,
            "paidAIRequests": 0,
            "excludedNode": a.exclude_node,
        }
    )
)
