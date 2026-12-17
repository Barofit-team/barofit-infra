#!/usr/bin/env python3
"""Fail closed before OIDC credentials if the manual approval environment is absent/relaxed."""
import json, os, urllib.request


def check(environment, branches):
    rules = environment.get("protection_rules", [])
    reviewers = next((x for x in rules if x.get("type") == "required_reviewers"), {})
    if not reviewers.get("reviewers") or not reviewers.get("prevent_self_review"):
        raise ValueError("Independent manual reviewer is required")
    if environment.get("can_admins_bypass", True):
        raise ValueError("Administrator approval bypass must be disabled")
    policy = environment.get("deployment_branch_policy") or {}
    if not policy.get("custom_branch_policies") or policy.get("protected_branches"):
        raise ValueError("Explicit main-only deployment policy required")
    configured = branches.get("branch_policies", [])
    if (
        len(configured) != 1
        or configured[0].get("name") != "main"
        or configured[0].get("type") != "branch"
    ):
        raise ValueError("Only main may deploy")


def main():
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("Apply requires main")
    repo = os.environ["GITHUB_REPOSITORY"]
    base = f"https://api.github.com/repos/{repo}/environments/terraform-verification"

    def get(url):
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "barofit-terraform-guard",
            },
        )
        with urllib.request.urlopen(req, timeout=20) as x:
            return json.load(x)

    check(get(base), get(base + "/deployment-branch-policies"))
    print("Independent approval and main-only environment verified")


if __name__ == "__main__":
    main()
