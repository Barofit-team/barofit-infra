import datetime, json, pathlib, subprocess, time
import argparse

_parser = argparse.ArgumentParser()
_parser.add_argument("--workdir", required=True)
_parser.add_argument("--kubeconfig", required=True)
_arguments = _parser.parse_args()

r = pathlib.Path(_arguments.workdir)
manifest = json.loads((r / "run.json").read_text())
previous = None
for attempt in range(100):
    db = json.loads(
        subprocess.check_output(
            [
                "aws",
                "--profile",
                "barofit",
                "--region",
                "ap-northeast-2",
                "rds",
                "describe-db-instances",
                "--db-instance-identifier",
                manifest["target"],
            ]
        )
    )["DBInstances"][0]
    status = db["DBInstanceStatus"]
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if status != previous:
        event = {"at": now, "status": status}
        with (r / "restore-events.jsonl").open("a") as stream:
            stream.write(json.dumps(event) + "\n")
        print(json.dumps(event), flush=True)
        previous = status
    if status == "available":
        result = {
            "firstObservedAvailableAt": now,
            "endpoint": db["Endpoint"]["Address"],
            "port": db["Endpoint"]["Port"],
            "encrypted": db["StorageEncrypted"],
            "public": db["PubliclyAccessible"],
            "status": status,
            "securityGroups": db["VpcSecurityGroups"],
            "instanceClass": db["DBInstanceClass"],
        }
        (r / "rds-available.json").write_text(json.dumps(result, indent=2))
        break
    if status in [
        "failed",
        "incompatible-restore",
        "incompatible-network",
        "storage-full",
    ]:
        raise SystemExit("Recovery instance entered failure state: " + status)
    time.sleep(30)
else:
    raise SystemExit("Restore observation timed out; keep run manifest for cleanup")
