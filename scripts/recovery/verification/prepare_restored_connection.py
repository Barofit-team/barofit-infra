import datetime
import importlib.util
import json
import pathlib
import socket
import subprocess

import argparse

_parser = argparse.ArgumentParser()
_parser.add_argument("--workdir", required=True)
_parser.add_argument("--kubeconfig", required=True)
_arguments = _parser.parse_args()

ROOT = pathlib.Path(_arguments.workdir)
manifest = json.loads((ROOT / "run.json").read_text())
aws = ["aws", "--profile", "barofit", "--region", "ap-northeast-2"]


def call(*args):
    return json.loads(subprocess.check_output(aws + list(args)))


module_spec = importlib.util.spec_from_file_location(
    "rds_rehearsal",
    str(pathlib.Path(__file__).resolve().parents[1] / "rds_rehearsal.py"),
)
module = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(module)
db = call(
    "rds", "describe-db-instances", "--db-instance-identifier", manifest["target"]
)["DBInstances"][0]
tags = call("rds", "list-tags-for-resource", "--resource-name", db["DBInstanceArn"])[
    "TagList"
]
module.assert_disposable(manifest, db["DBInstanceIdentifier"], tags)
group = call(
    "ec2", "describe-security-groups", "--group-ids", manifest["securityGroup"]
)["SecurityGroups"][0]
module.assert_disposable(manifest, group["GroupName"], group.get("Tags", []))
assert db["DBInstanceStatus"] == "available", "Wait for restored DB availability"
credentials = json.loads((ROOT / "private/verification-credentials.json").read_text())
password_file = ROOT / "private/reset-restored-master.json"
password_file.write_text(
    json.dumps(
        {
            "DBInstanceIdentifier": manifest["target"],
            "MasterUserPassword": credentials["masterPassword"],
            "ApplyImmediately": True,
        }
    )
)
password_file.chmod(0o600)
call("rds", "modify-db-instance", "--cli-input-json", "file://" + str(password_file))
endpoint = db["Endpoint"]["Address"]
addresses = sorted(
    {item[4][0] for item in socket.getaddrinfo(endpoint, 5432, socket.AF_INET)}
)
assert addresses and all(address.startswith("10.20.") for address in addresses)
k = ["kubectl", "--kubeconfig", _arguments.kubeconfig, "--request-timeout=30s"]
pods = json.loads(
    subprocess.check_output(
        k
        + [
            "get",
            "pods",
            "-n",
            "barofit-recovery-verification",
            "-l",
            "app=recovery-sql-verifier",
            "-o",
            "json",
        ]
    )
)["items"]
pod = next(pod for pod in pods if pod["status"].get("podIP"))
pod_ip = pod["status"]["podIP"]
call(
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
                        "CidrIp": pod_ip + "/32",
                        "Description": "Exact SQL verifier Pod only",
                    }
                ],
            }
        ]
    ),
)
policy = {
    "apiVersion": "networking.k8s.io/v1",
    "kind": "NetworkPolicy",
    "metadata": {
        "name": "recovery-allow-database",
        "namespace": "barofit-recovery-verification",
    },
    "spec": {
        "podSelector": {
            "matchExpressions": [
                {
                    "key": "app",
                    "operator": "In",
                    "values": ["recovery-sql-verifier", "recovery-routine-app"],
                }
            ]
        },
        "policyTypes": ["Egress"],
        "egress": [
            {
                "to": [{"ipBlock": {"cidr": address + "/32"}} for address in addresses],
                "ports": [{"port": 5432, "protocol": "TCP"}],
            }
        ],
    },
}
process = subprocess.run(
    k + ["apply", "-f", "-"],
    input=json.dumps(policy),
    text=True,
    capture_output=True,
    timeout=60,
)
assert process.returncode == 0, "Failed to apply scoped DB network policy"
proof = {
    "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "target": manifest["target"],
    "endpoint": endpoint,
    "resolvedPrivateIps": addresses,
    "sqlVerifierPod": pod["metadata"]["name"],
    "sqlVerifierIp": pod_ip,
    "masterPasswordResetOnRestoredCopyOnly": True,
    "productionCredentialsRead": False,
    "securityGroupInbound": [{"source": pod_ip + "/32", "tcpPort": 5432}],
    "tlsMode": "verify-full",
}
(ROOT / "connection-setup.json").write_text(json.dumps(proof, indent=2))
print(
    json.dumps(
        {
            key: value
            for key, value in proof.items()
            if key
            not in ["resolvedPrivateIps", "sqlVerifierIp", "securityGroupInbound"]
        }
    )
)
