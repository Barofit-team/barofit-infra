#!/usr/bin/env python3
"""Fail CI if access controls broaden or break declared service dependencies."""
import json
import pathlib
import sys
import yaml
from render_access_policies import MATRIX, TARGET, names, policies, render

ROOT = pathlib.Path(__file__).resolve().parents[2]


def validate(documents):
    matrix = json.loads(MATRIX.read_text())
    expected = policies(matrix)
    actual = {
        d["metadata"]["name"]: d
        for d in documents
        if d and d.get("kind") == "NetworkPolicy"
    }
    assert len(actual) == 7, "Exactly seven service-scoped policies required"
    for desired in expected:
        found = actual[desired["metadata"]["name"]]
        assert (
            found["spec"] == desired["spec"]
        ), "Rendered call graph differs from reviewed matrix"
    deployments = [d for d in documents if d and d.get("kind") == "Deployment"]
    accounts = {
        d["metadata"]["name"]
        for d in documents
        if d and d.get("kind") == "ServiceAccount"
    }
    for service in matrix["services"]:
        assert names(service)[0] in accounts, "Dedicated service account missing"
        for name in names(service):
            workload = next(d for d in deployments if d["metadata"]["name"] == name)
            spec = workload["spec"]["template"]["spec"]
            assert (
                spec["serviceAccountName"] == names(service)[0]
            ), "Wrong service identity"
            assert (
                spec["automountServiceAccountToken"] is False
            ), "Unnecessary Kubernetes API token"
    for service in ["report", "coach"]:
        for name in names(service):
            workload = next(d for d in deployments if d["metadata"]["name"] == name)
            container = next(
                c
                for c in workload["spec"]["template"]["spec"]["containers"]
                if c["name"] == service
            )
            assert all(
                e.get("secretRef", {}).get("name") != "barofit-openaillm-secrets"
                for e in container.get("envFrom", [])
            ), "Full LLM Secret leaked into OpenAI-only service"
            projected = {
                e["name"]
                for e in container.get("env", [])
                if e.get("valueFrom", {}).get("secretKeyRef", {}).get("name")
                == "barofit-openaillm-secrets"
            }
            assert projected == {"OPENAI_API_KEY", "OPENAI_MODEL"}
    secret_policy = json.loads(
        (ROOT / "infra/security/access-control/eso-secrets-policy.json").read_text()
    )
    statement = secret_policy["Statement"][0]
    assert set(statement["Action"]) == {
        "secretsmanager:GetSecretValue",
        "secretsmanager:DescribeSecret",
    }
    assert len(statement["Resource"]) == 13
    assert all(
        "*" not in arn and arn.endswith("-??????") for arn in statement["Resource"]
    )
    source = (ROOT / "infra/terraform/environments/prod/eso_iam.tf").read_text()
    assert all(
        '"' + arn + '"' in source for arn in statement["Resource"]
    ), "Terraform and rollout policy diverged"
    assert (
        TARGET.read_text() == render()
    ), "Regenerate policies after editing the matrix"


if __name__ == "__main__":
    validate(list(yaml.safe_load_all(pathlib.Path(sys.argv[1]).read_text())))
    print(
        "PASS: seven policies, thirteen workload identities, no default API tokens, thirteen approved Secrets"
    )
