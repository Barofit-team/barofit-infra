#!/usr/bin/env python3
"""Redacted Terraform plans; private versioned saved plans; bounded verification apply."""
import argparse, datetime, hashlib, json, math, os, pathlib, re, subprocess, tempfile, time

ROOT = pathlib.Path(__file__).resolve().parents[2]
BUCKET = "barofit-dev-tfstate-373514675861-ap-northeast-2"
STACKS = {
    "verification": "infra/terraform/environments/verification",
    "prod": "infra/terraform/environments/prod",
}
LOG_NAME = "/barofit/terraform/operations-verification"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def actionable(plan):
    return [
        x
        for x in plan.get("resource_changes", [])
        if x.get("mode", "managed") == "managed"
        and x["change"]["actions"] not in [["no-op"], ["read"]]
    ]


def summarize(plan):
    def item(x):
        c = x["change"]
        before = c.get("before") or {}
        after = c.get("after") or {}
        return {
            "address": x["address"],
            "actions": c["actions"],
            "changedAttributes": sorted(
                k for k in set(before) | set(after) if before.get(k) != after.get(k)
            ),
        }

    changes = [item(x) for x in actionable(plan)]
    return {
        "actionableChangeCount": len(changes),
        "actionableChanges": changes,
        "observedStateDifferenceCount": len(plan.get("resource_drift", [])),
        "observedStateDifferences": [item(x) for x in plan.get("resource_drift", [])],
        "destructive": any("delete" in x["actions"] for x in changes),
        "containsResourceValues": False,
    }


def guard_verification(plan):
    for x in actionable(plan):
        c = x["change"]
        after = c.get("after") or {}
        if (
            x["address"] != "aws_cloudwatch_log_group.verification"
            or x["type"] != "aws_cloudwatch_log_group"
        ):
            raise ValueError("Only the isolated verification log group may change")
        if c["actions"] not in [["create"], ["update"]]:
            raise ValueError("Delete/replacement is not allowed")
        if after.get("name") != LOG_NAME or after.get("retention_in_days") != 7:
            raise ValueError("Unexpected verification resource settings")
        if after.get("tags", {}).get("VerificationState") != "approved":
            raise ValueError("Only the reviewed verification marker is allowed")


def guard_saved(stack, source, latest, created, key, run_id):
    if stack != "verification":
        raise ValueError("Production apply is not enabled")
    if not re.fullmatch("[0-9a-f]{40}", source) or source != latest:
        raise ValueError("Source is stale or is not current main")
    age = time.time() - float(created)
    if not math.isfinite(age) or age < 0 or age > 3600:
        raise ValueError("Saved plan expired; produce a new plan")
    if (
        not str(run_id).isdigit()
        or key != f"operations/plans/verification/{run_id}/{source}/plan.tfplan"
    ):
        raise ValueError("Unexpected private plan key")


def command(args, cwd=None):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(
            "Command failed; raw output retained only on the private runner"
        )
    return r.stdout


def aws(*args):
    return json.loads(
        command(["aws", "--region", "ap-northeast-2", *args, "--output", "json"])
        or "{}"
    )


def setup(stack, private):
    if aws("sts", "get-caller-identity")["Account"] != "373514675861":
        raise ValueError("Unexpected AWS account")
    directory = ROOT / STACKS[stack]
    command(["terraform", "init", "-input=false", "-lockfile=readonly"], directory)
    extra = []
    if stack == "prod":
        version = os.environ.get("TF_PROD_INPUTS_VERSION")
        if not version:
            raise ValueError("Reviewed production input version is required")
        path = private / "prod.tfvars.json"
        aws(
            "s3api",
            "get-object",
            "--bucket",
            BUCKET,
            "--key",
            "operations/inputs/prod.tfvars.json",
            "--version-id",
            version,
            str(path),
        )
        os.chmod(path, 0o600)
        values = json.loads(path.read_text())
        if set(values) != {"eks_public_access_cidrs"}:
            raise ValueError(
                "Stored production inputs must contain only non-secret CIDRs"
            )
        # Existing remote state already contains this password. Do not copy it to new storage/artifacts.
        state = json.loads(command(["terraform", "state", "pull"], directory))
        db = next(
            x
            for x in state["resources"]
            if x.get("mode") == "managed"
            and x["type"] == "aws_db_instance"
            and x["name"] == "main"
        )
        values["rds_password"] = db["instances"][0]["attributes"]["password"]
        assert values["rds_password"]
        path.write_text(json.dumps(values))
        os.chmod(path, 0o600)
        extra = ["-var-file=" + str(path)]
    return directory, extra


def make_plan(stack, private):
    directory, extra = setup(stack, private)
    binary = private / "plan.tfplan"
    r = subprocess.run(
        [
            "terraform",
            "plan",
            "-input=false",
            "-no-color",
            "-lock-timeout=60s",
            "-detailed-exitcode",
            "-out=" + str(binary),
            *extra,
        ],
        cwd=directory,
        capture_output=True,
        text=True,
    )
    (private / "terraform.log").write_text(r.stdout + r.stderr)
    if r.returncode not in [0, 2]:
        raise RuntimeError(
            "Terraform plan failed. Raw provider output is not published."
        )
    plan = json.loads(command(["terraform", "show", "-json", str(binary)], directory))
    summary = summarize(plan)
    if stack == "verification":
        guard_verification(plan)
    return directory, binary, plan, summary


def public_summary(data, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
    step = os.environ.get("GITHUB_STEP_SUMMARY")
    if step:
        with open(step, "a") as f:
            f.write("Terraform " + data["stack"] + "\n\n")
            f.write(
                "Actionable changes: "
                + str(data["actionableChangeCount"])
                + "; observed state differences: "
                + str(data["observedStateDifferenceCount"])
                + "\n\n"
            )
            f.write("Raw plan/state/resource values are not included.\n\n")
            for c in data["actionableChanges"]:
                f.write("- " + c["address"] + ": " + ",".join(c["actions"]) + "\n")
    print(json.dumps(data))


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="action", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--stack", choices=STACKS, required=True)
    plan.add_argument("--publish", action="store_true")
    plan.add_argument("--fail-on-changes", action="store_true")
    plan.add_argument("--summary", type=pathlib.Path, required=True)
    apply = sub.add_parser("apply")
    apply.add_argument("--key", required=True)
    apply.add_argument("--version", required=True)
    apply.add_argument("--sha256", required=True)
    apply.add_argument("--source", required=True)
    apply.add_argument("--created", required=True)
    apply.add_argument("--lock-sha256", required=True)
    apply.add_argument("--summary", type=pathlib.Path, required=True)
    a = p.parse_args()
    private = pathlib.Path(
        tempfile.mkdtemp(prefix="terraform-private-", dir=os.environ.get("RUNNER_TEMP"))
    )
    os.chmod(private, 0o700)
    if a.action == "plan":
        directory, binary, raw, summary = make_plan(a.stack, private)
        source = command(["git", "rev-parse", "HEAD"], ROOT).strip()
        created = int(time.time())
        summary.update(
            stack=a.stack,
            sourceSha=source,
            createdAt=created,
            expiresAt=created + 3600,
            planSHA256=sha(binary.read_bytes()),
            providerLockSHA256=sha((directory / ".terraform.lock.hcl").read_bytes()),
        )
        outputs = {
            "has_changes": str(bool(summary["actionableChangeCount"])).lower(),
            "source": source,
            "created": str(created),
            "sha256": summary["planSHA256"],
            "lock_sha256": summary["providerLockSHA256"],
        }
        if a.publish:
            if a.stack != "verification":
                raise ValueError("Production raw plans must never be published")
            run_id = os.environ["GITHUB_RUN_ID"]
            assert run_id.isdigit()
            key = f"operations/plans/{a.stack}/{run_id}/{source}/plan.tfplan"
            uploaded = aws(
                "s3api",
                "put-object",
                "--bucket",
                BUCKET,
                "--key",
                key,
                "--body",
                str(binary),
                "--server-side-encryption",
                "AES256",
            )
            version = uploaded.get("VersionId")
            assert (
                version and version != "null"
            ), "Versioned private storage is required"
            outputs.update(key=key, version=version)
            summary.update(privatePlanKey=key, privatePlanVersion=version)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                for k, v in outputs.items():
                    f.write(k + "=" + v + "\n")
        public_summary(summary, a.summary)
        if a.fail_on_changes and summary["actionableChangeCount"]:
            raise SystemExit(2)
    else:
        if os.environ.get("GITHUB_REF") != "refs/heads/main":
            raise ValueError("Apply requires main")
        latest = command(
            ["git", "ls-remote", "--heads", "origin", "main"], ROOT
        ).split()[0]
        guard_saved(
            "verification",
            a.source,
            latest,
            a.created,
            a.key,
            os.environ["GITHUB_RUN_ID"],
        )
        directory, extra = setup("verification", private)
        if sha((directory / ".terraform.lock.hcl").read_bytes()) != a.lock_sha256:
            raise ValueError("Provider lock changed")
        binary = private / "approved.tfplan"
        aws(
            "s3api",
            "get-object",
            "--bucket",
            BUCKET,
            "--key",
            a.key,
            "--version-id",
            a.version,
            str(binary),
        )
        if sha(binary.read_bytes()) != a.sha256:
            raise ValueError("Saved plan checksum mismatch")
        raw = json.loads(
            command(["terraform", "show", "-json", str(binary)], directory)
        )
        guard_verification(raw)
        command(
            ["terraform", "apply", "-input=false", "-no-color", str(binary)], directory
        )
        _, _, _, summary = make_plan("verification", private)
        summary.update(stack="verification", approvedPlanSHA256=a.sha256, applied=True)
        public_summary(summary, a.summary)
        if summary["actionableChangeCount"]:
            raise RuntimeError("Post-apply plan is not clean")


if __name__ == "__main__":
    main()
