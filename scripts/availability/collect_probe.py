#!/usr/bin/env python3
"""Collect bounded private-free probe metrics, then remove only that probe's resources."""
import argparse, json, pathlib, re, subprocess

p = argparse.ArgumentParser()
p.add_argument("--kubeconfig", required=True)
p.add_argument("--phase", required=True)
p.add_argument("--output", type=pathlib.Path, required=True)
a = p.parse_args()
if not re.fullmatch("[a-z][a-z0-9-]{0,35}", a.phase):
    raise SystemExit("Invalid phase name")
name = "availability-" + a.phase
base = ["kubectl", "--kubeconfig", a.kubeconfig, "-n", "barofit-security-verification"]
a.output.mkdir(parents=True, exist_ok=True)
r = subprocess.run(
    base + ["exec", name, "-c", "probe", "--", "test", "-f", "/results/done"],
    capture_output=True,
    timeout=25,
)
if r.returncode:
    raise SystemExit("Probe has not completed; preserve running resources")
for file in ["summary.json", "metrics.json", "events.log", "exit-code"]:
    r = subprocess.run(
        base + ["exec", name, "-c", "probe", "--", "cat", "/results/" + file],
        capture_output=True,
        timeout=45,
    )
    if r.returncode:
        raise RuntimeError("Collection failed: " + file)
    (a.output / file).write_bytes(r.stdout)
summary = json.loads((a.output / "summary.json").read_text())
metrics = summary["metrics"]
print(
    json.dumps(
        {
            "phase": a.phase,
            "exitCode": (a.output / "exit-code").read_text().strip(),
            "httpFailureRate": metrics.get("http_req_failed", {})
            .get("values", {})
            .get("rate"),
            "httpP95ms": metrics.get("http_req_duration", {})
            .get("values", {})
            .get("p(95)"),
            "wsAuthenticated": metrics.get("ws_authenticated", {})
            .get("values", {})
            .get("count"),
            "sessionConsistency": metrics.get("session_consistency", {})
            .get("values", {})
            .get("rate"),
        }
    )
)
for kind in ["pod", "secret", "configmap"]:
    subprocess.run(
        base + ["delete", kind, name, "--ignore-not-found", "--wait=false"],
        capture_output=True,
        check=True,
    )
