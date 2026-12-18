"""Admit only the current isolated recovery app Pod to its tagged recovery DB SG."""
import argparse
import datetime
import importlib.util
import json
import pathlib
import subprocess
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--workdir", required=True)
parser.add_argument("--kubeconfig", required=True)
args = parser.parse_args()
root = pathlib.Path(args.workdir)
manifest = json.loads((root / "run.json").read_text())
spec = importlib.util.spec_from_file_location(
    "rehearsal", pathlib.Path(__file__).resolve().parents[1] / "rds_rehearsal.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
rehearsal = module.Rehearsal(root)
group = rehearsal.aws(
    "ec2", "describe-security-groups", "--group-ids", manifest["securityGroup"]
)["SecurityGroups"][0]
module.assert_disposable(manifest, group["GroupName"], group.get("Tags", []))
kube = ["kubectl", "--kubeconfig", args.kubeconfig]
for attempt in range(60):
    pods = json.loads(
        subprocess.check_output(
            kube
            + [
                "get",
                "pods",
                "-n",
                "barofit-recovery-verification",
                "-l",
                "app=recovery-routine-app",
                "-o",
                "json",
            ]
        )
    )["items"]
    candidates = sorted(
        (p for p in pods if not p["metadata"].get("deletionTimestamp")),
        key=lambda p: p["metadata"]["creationTimestamp"],
        reverse=True,
    )
    if candidates and candidates[0]["status"].get("podIP"):
        pod = candidates[0]
        break
    time.sleep(2)
else:
    raise SystemExit("No isolated app Pod IP assigned")
address = pod["status"]["podIP"]
assert address.startswith(
    ("10.20.11.", "10.20.12.")
), "Expected private application subnet"
old_file = root / "app-network-setup.json"
old = json.loads(old_file.read_text()) if old_file.exists() else {}
cidr = address + "/32"
existing = {
    peer["CidrIp"]
    for rule in group.get("IpPermissions", [])
    for peer in rule.get("IpRanges", [])
    if rule.get("FromPort") == 5432
}
if cidr not in existing:
    rehearsal.aws(
        "ec2",
        "authorize-security-group-ingress",
        "--group-id",
        manifest["securityGroup"],
        "--ip-permissions",
        json.dumps(
            [
                {
                    "IpProtocol": "tcp",
                    "FromPort": 5432,
                    "ToPort": 5432,
                    "IpRanges": [
                        {
                            "CidrIp": cidr,
                            "Description": "Exact read-only restored app Pod only",
                        }
                    ],
                }
            ]
        ),
    )
if old.get("ip") and old["ip"] != address and old["ip"] + "/32" in existing:
    rehearsal.aws(
        "ec2",
        "revoke-security-group-ingress",
        "--group-id",
        manifest["securityGroup"],
        "--ip-permissions",
        json.dumps(
            [
                {
                    "IpProtocol": "tcp",
                    "FromPort": 5432,
                    "ToPort": 5432,
                    "IpRanges": [{"CidrIp": old["ip"] + "/32"}],
                }
            ]
        ),
    )
result = {
    "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "pod": pod["metadata"]["name"],
    "ip": address,
    "allowedCidr": cidr,
    "port": 5432,
}
old_file.write_text(json.dumps(result, indent=2))
print("Exact isolated recovery app Pod IP admitted; no production SG changed")
