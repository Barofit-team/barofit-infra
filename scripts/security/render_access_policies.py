#!/usr/bin/env python3
"""Render the reviewed L3/L4 call graph; no broad namespace default deny."""
import json
import pathlib
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
MATRIX = ROOT / "infra/security/access-control/access-matrix.json"
TARGET = ROOT / "infra/umbrella/templates/access-network-policies.yaml"


def names(service):
    base = service if service == "gateway" else service + "-service"
    return [base] if service == "gateway" else [base, base + "-canary"]


def selector(service):
    return {
        "matchExpressions": [
            {
                "key": "app.kubernetes.io/name",
                "operator": "In",
                "values": names(service),
            }
        ]
    }


def ports(*values):
    return [{"port": value, "protocol": "TCP"} for value in values]


def namespace(name, labels=None):
    result = {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": name}}
    }
    if labels:
        result["podSelector"] = {"matchLabels": labels}
    return result


def policies(matrix, ns="{{ .Release.Namespace }}"):
    services = matrix["services"]
    result = []
    for service, config in services.items():
        callers = [
            other for other, spec in services.items() if service in spec["calls"]
        ]
        ingress = []
        if callers:
            ingress.append(
                {
                    "from": [{"podSelector": selector(other)} for other in callers],
                    "ports": ports(config["port"]),
                }
            )
        if service == "gateway":
            ingress.append(
                {
                    "from": [
                        {"ipBlock": {"cidr": cidr}} for cidr in matrix["albSubnets"]
                    ],
                    "ports": ports(8080),
                }
            )
            # The admin website and coach use the API; other application pods do not.
            ingress.append(
                {
                    "from": [
                        {"podSelector": {"matchLabels": {"app": "barofit-admin"}}},
                        {"podSelector": selector("coach")},
                    ],
                    "ports": ports(8080),
                }
            )
        metric_port = (
            8080 if service == "gateway" else 8000 if service == "coach" else 9091
        )
        ingress.append(
            {
                "from": [
                    namespace(
                        matrix["monitoringNamespace"],
                        {"app.kubernetes.io/name": "prometheus"},
                    )
                ],
                "ports": ports(metric_port, 15090, 15020),
            }
        )
        egress = [
            {
                "to": [namespace("kube-system", {"k8s-app": "kube-dns"})],
                "ports": [
                    {"port": 53, "protocol": protocol} for protocol in ["UDP", "TCP"]
                ],
            }
        ]
        for destination in config["calls"]:
            egress.append(
                {
                    "to": [{"podSelector": selector(destination)}],
                    "ports": ports(services[destination]["port"]),
                }
            )
        if service != "gateway":
            egress.append(
                {
                    "to": [{"ipBlock": {"cidr": cidr}} for cidr in matrix["dbSubnets"]],
                    "ports": ports(5432),
                }
            )
        egress.append(
            {
                "to": [
                    namespace(
                        matrix["monitoringNamespace"], {"app": "barofit-collector"}
                    )
                ],
                "ports": ports(4317, 4318),
            }
        )
        egress.append(
            {
                "to": [namespace(matrix["istioNamespace"], {"app": "istiod"})],
                "ports": ports(15012),
            }
        )
        if config.get("https"):
            egress.append(
                {
                    "to": [
                        {
                            "ipBlock": {
                                "cidr": "0.0.0.0/0",
                                "except": matrix["externalExceptions"],
                            }
                        }
                    ],
                    "ports": ports(443),
                }
            )
        if config.get("podIdentity"):
            egress.append(
                {"to": [{"ipBlock": {"cidr": "169.254.170.23/32"}}], "ports": ports(80)}
            )
        result.append(
            {
                "apiVersion": "networking.k8s.io/v1",
                "kind": "NetworkPolicy",
                "metadata": {
                    "name": "barofit-access-" + service,
                    "namespace": ns,
                    "annotations": {"argocd.argoproj.io/sync-wave": "-5"},
                    "labels": {
                        "app.kubernetes.io/part-of": "barofit",
                        "barofit.cloud/security": "service-access",
                    },
                },
                "spec": {
                    "podSelector": selector(service),
                    "policyTypes": ["Ingress", "Egress"],
                    "ingress": ingress,
                    "egress": egress,
                },
            }
        )
    return result


def render():
    matrix = json.loads(MATRIX.read_text())
    return (
        "{{- if ((.Values.global | default dict).accessControl | default dict).enabled }}\n# Generated by scripts/security/render_access_policies.py; edit access-matrix.json.\n"
        + yaml.safe_dump_all(policies(matrix), sort_keys=False)
        + "{{- end }}\n"
    )


if __name__ == "__main__":
    TARGET.write_text(render())
