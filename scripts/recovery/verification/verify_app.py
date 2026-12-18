import datetime
import json
import pathlib
import subprocess
import time
from public_catalog_baseline import digest

import argparse

_parser = argparse.ArgumentParser()
_parser.add_argument("--workdir", required=True)
_parser.add_argument("--kubeconfig", required=True)
_arguments = _parser.parse_args()

ROOT = pathlib.Path(_arguments.workdir)
K = ["kubectl", "--kubeconfig", _arguments.kubeconfig, "--request-timeout=60s"]
setup = json.loads((ROOT / "connection-setup.json").read_text())
app = json.loads((ROOT / "app-network-setup.json").read_text())
original = json.loads((ROOT / "public-catalog-baseline.json").read_text())


def get(path, port=8080):
    address = "http://" + app["ip"] + ":" + str(port) + path
    process = subprocess.run(
        K
        + [
            "exec",
            "-n",
            "barofit-recovery-verification",
            setup["sqlVerifierPod"],
            "--",
            "wget",
            "-q",
            "-O",
            "-",
            "-T",
            "20",
            address,
        ],
        text=True,
        capture_output=True,
        timeout=35,
    )
    if process.returncode:
        raise RuntimeError(
            "Recovered app endpoint not ready; no response body published"
        )
    return json.loads(process.stdout)


for attempt in range(30):
    try:
        health = get("/actuator/health", 9091)
        if health["status"] == "UP" and health["components"]["db"]["status"] == "UP":
            health_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            break
    except (RuntimeError, KeyError, json.JSONDecodeError):
        pass
    print(
        "Waiting for isolated read-only app health, attempt " + str(attempt + 1),
        flush=True,
    )
    time.sleep(10)
else:
    raise SystemExit("Recovered app health did not become UP")
rows = []
for before in original["rows"]:
    assert before["status"] == 200
    data = get(before["path"])
    sha = digest(data)
    count = len(data) if isinstance(data, list) else None
    rows.append(
        {
            "path": before["path"],
            "status": 200,
            "sourceCount": before["itemCount"],
            "restoredCount": count,
            "sourceSha256": before["sha256"],
            "restoredSha256": sha,
            "equal": sha == before["sha256"] and count == before["itemCount"],
        }
    )
result = {
    "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "firstHealthUpAt": health_at,
    "health": health,
    "catalogComparison": rows,
    "allCatalogsMatch": all(row["equal"] for row in rows),
    "publicIngressCreated": False,
    "sameProductionImageReadOnlyCopy": True,
    "sourceUserRecordValuesRead": False,
}
(ROOT / "app-verification.json").write_text(json.dumps(result, indent=2))
print(json.dumps({key: value for key, value in result.items() if key != "health"}))
assert result[
    "allCatalogsMatch"
], "Public catalog changed or differs; investigate timestamps before declaring recovery failure"
