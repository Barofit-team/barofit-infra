#!/usr/bin/env python3
"""Exercise the same seven policies in an isolated namespace using real TCP probes.

Creates only named verification Deployments, never labels a probe in production
as an application. All images are reused from the running coach deployment.
"""
import argparse
import datetime
import json
import pathlib
import subprocess
import time
from render_access_policies import MATRIX, names, policies

NAMESPACE = "barofit-access-verification"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument(
        "--phase",
        choices=["prepare", "before", "enforce", "after", "cleanup"],
        required=True,
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    command = ["kubectl", "--kubeconfig", args.kubeconfig, "--request-timeout=30s"]

    def kubectl(*parts, obj=None):
        response = subprocess.run(
            command + list(parts),
            input=json.dumps(obj) if obj is not None else None,
            text=True,
            capture_output=True,
            timeout=100,
        )
        if response.returncode:
            raise RuntimeError(response.stderr[-3000:])
        return response.stdout

    matrix = json.loads(MATRIX.read_text())
    if args.phase == "prepare":
        live = json.loads(
            kubectl("get", "deployment", "coach-service", "-n", "barofit", "-o", "json")
        )
        image = next(
            c["image"]
            for c in live["spec"]["template"]["spec"]["containers"]
            if c["name"] == "coach"
        )
        server = "import http.server,threading,time\nfor p in [8000,8080,9091]:\n s=http.server.ThreadingHTTPServer(('0.0.0.0',p),http.server.BaseHTTPRequestHandler);threading.Thread(target=s.serve_forever,daemon=True).start()\ntime.sleep(3600)"
        resources = [
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {
                    "name": NAMESPACE,
                    "labels": {
                        "barofit.cloud/purpose": "access-verification",
                        "istio-injection": "disabled",
                    },
                },
            }
        ]
        for service in matrix["services"]:
            label = {
                "app.kubernetes.io/name": names(service)[0],
                "barofit.cloud/verification-role": service,
            }
            resources.append(
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "metadata": {"name": "verify-" + service, "namespace": NAMESPACE},
                    "spec": {
                        "replicas": 1,
                        "selector": {"matchLabels": label},
                        "template": {
                            "metadata": {
                                "labels": label,
                                "annotations": {"sidecar.istio.io/inject": "false"},
                            },
                            "spec": {
                                "automountServiceAccountToken": False,
                                "terminationGracePeriodSeconds": 1,
                                "containers": [
                                    {
                                        "name": "probe",
                                        "image": image,
                                        "command": ["python", "-c", server],
                                        "resources": {
                                            "requests": {
                                                "cpu": "10m",
                                                "memory": "32Mi",
                                            },
                                            "limits": {"cpu": "100m", "memory": "64Mi"},
                                        },
                                        "securityContext": {
                                            "allowPrivilegeEscalation": False,
                                            "capabilities": {"drop": ["ALL"]},
                                        },
                                        "readinessProbe": {
                                            "tcpSocket": {"port": 8080},
                                            "periodSeconds": 2,
                                        },
                                    }
                                ],
                            },
                        },
                    },
                }
            )
        kubectl(
            "apply",
            "-f",
            "-",
            obj={"apiVersion": "v1", "kind": "List", "items": resources},
        )
        print("Verification namespace and seven probes prepared", flush=True)
        return
    if args.phase == "cleanup":
        kubectl("delete", "namespace", NAMESPACE, "--ignore-not-found", "--wait=false")
        print("Verification namespace deletion requested")
        return
    if args.phase == "enforce":
        kubectl(
            "apply",
            "-f",
            "-",
            obj={
                "apiVersion": "v1",
                "kind": "List",
                "items": policies(matrix, NAMESPACE),
            },
        )
        print("Seven policies applied only to verification namespace")
        return
    pods = json.loads(kubectl("get", "pods", "-n", NAMESPACE, "-o", "json"))["items"]
    targets = {}
    for pod in pods:
        role = pod["metadata"]["labels"].get("barofit.cloud/verification-role")
        if role and any(
            c["type"] == "Ready" and c["status"] == "True"
            for c in pod["status"].get("conditions", [])
        ):
            targets[role] = {
                "pod": pod["metadata"]["name"],
                "ip": pod["status"]["podIP"],
                "port": matrix["services"][role]["port"],
            }
    if set(targets) != set(matrix["services"]):
        raise RuntimeError("Not all seven verification pods are Ready")
    probe = "import socket,json,time,concurrent.futures\ntargets=json.loads(__import__('sys').argv[1])\ndef run(t):\n start=time.monotonic();ok=False;err=None\n try:\n  s=socket.create_connection((t['ip'],t['port']),2);s.close();ok=True\n except OSError as e:err=type(e).__name__\n return dict(destination=t['name'],connected=ok,durationMs=round((time.monotonic()-start)*1000,2),error=err)\nprint(json.dumps(list(concurrent.futures.ThreadPoolExecutor(max_workers=6).map(run,targets))))"
    results = []
    for source, source_target in targets.items():
        destinations = [
            {"name": name, **target}
            for name, target in targets.items()
            if name != source
        ]
        output = kubectl(
            "exec",
            "-n",
            NAMESPACE,
            source_target["pod"],
            "--",
            "python",
            "-c",
            probe,
            json.dumps(destinations),
        )
        rows = json.loads(output)
        for row in rows:
            row["source"] = source
            row["intendedAllowed"] = (
                row["destination"] in matrix["services"][source]["calls"]
            )
            row["passed"] = row["connected"] == (
                args.phase == "before" or row["intendedAllowed"]
            )
        results.extend(rows)
        print(
            source + ": " + str(sum(r["passed"] for r in rows)) + "/6 expected",
            flush=True,
        )
    result = {
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "phase": args.phase,
        "namespace": NAMESPACE,
        "realTcpProbes": True,
        "cases": results,
        "total": len(results),
        "passed": sum(r["passed"] for r in results),
        "requiredConnected": sum(
            r["connected"] and r["intendedAllowed"] for r in results
        ),
        "unnecessaryConnected": sum(
            r["connected"] and not r["intendedAllowed"] for r in results
        ),
        "unnecessaryBlocked": sum(
            not r["connected"] and not r["intendedAllowed"] for r in results
        ),
    }
    (args.output / ("network-" + args.phase + ".json")).write_text(
        json.dumps(result, indent=2)
    )
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}))
    if result["passed"] != result["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
