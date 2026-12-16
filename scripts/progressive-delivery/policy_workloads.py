#!/usr/bin/env python3
"""Convert custom Rollout templates to Pods so Kyverno CI cannot skip them."""
import json, pathlib, subprocess, sys, yaml

root = pathlib.Path(__file__).resolve().parents[2]
items = [x for x in yaml.safe_load_all(pathlib.Path(sys.argv[1]).read_text()) if x]
rollouts = [x for x in items if x["kind"] == "Rollout"]
if len(rollouts) != 1:
    raise SystemExit("Expected exactly one Rollout; refusing an empty policy gate")
namespace = "barofit-security-verification"
ns = {
    "apiVersion": "v1",
    "kind": "Namespace",
    "metadata": {
        "name": namespace,
        "labels": {"kubernetes.io/metadata.name": namespace},
    },
}
r = rollouts[0]
template = r["spec"]["template"]
pod = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {
        "name": "progressive-rollout-template",
        "namespace": namespace,
        "labels": template["metadata"]["labels"],
    },
    "spec": template["spec"],
}
probe = json.loads(
    subprocess.check_output(
        [sys.executable, str(root / "scripts/progressive-delivery/render_probe.py")],
        text=True,
    )
)
probe_pods = [x for x in probe["items"] if x["kind"] == "Pod"]
if len(probe_pods) != 1:
    raise SystemExit("Expected exactly one mesh probe Pod")
print(yaml.safe_dump_all([ns, pod] + probe_pods, sort_keys=False))
