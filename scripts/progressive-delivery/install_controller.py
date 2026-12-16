#!/usr/bin/env python3
"""Install checksum-verified, namespace-scoped Argo Rollouts controller."""
import argparse, hashlib, json, pathlib, subprocess, tempfile, urllib.request

p = argparse.ArgumentParser()
p.add_argument("--kubeconfig", required=True)
p.add_argument("--helm", default="helm")
a = p.parse_args()
root = pathlib.Path(__file__).resolve().parents[2]
config = root / "infra/progressive-delivery"
v = json.loads((config / "versions.json").read_text())
data = urllib.request.urlopen(v["url"], timeout=60).read()
if hashlib.sha256(data).hexdigest() != v["chartSHA256"]:
    raise SystemExit("Official chart checksum mismatch")
with tempfile.TemporaryDirectory() as tmp:
    chart = pathlib.Path(tmp) / "rollouts.tgz"
    chart.write_bytes(data)
    subprocess.run(
        [
            a.helm,
            "upgrade",
            "--install",
            "progressive",
            str(chart),
            "--kubeconfig",
            a.kubeconfig,
            "-n",
            "argo-rollouts",
            "--create-namespace",
            "-f",
            str(config / "controller-values.yaml"),
            "--wait",
            "--timeout",
            "180s",
        ],
        check=True,
    )
subprocess.run(
    [
        "kubectl",
        "--kubeconfig",
        a.kubeconfig,
        "apply",
        "-f",
        str(config / "controller-target-rbac.yaml"),
    ],
    check=True,
)
