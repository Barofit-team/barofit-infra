#!/usr/bin/env python3
"""Observe GitOps rolling changes or perform one bounded, PDB-respecting node drain."""
import argparse, datetime, json, pathlib, subprocess, time
from safety import preflight

p = argparse.ArgumentParser()
p.add_argument("--kubeconfig", required=True)
p.add_argument("--mode", choices=["observe", "drain"], required=True)
p.add_argument("--node")
p.add_argument("--probe", help="Required live load-generator Pod name for drain")
p.add_argument("--seconds", type=int, default=360)
p.add_argument("--output", type=pathlib.Path, required=True)
a = p.parse_args()
if not 60 <= a.seconds <= 600:
    raise SystemExit("Bounded60..600second observation required")
a.output.mkdir(parents=True, exist_ok=True)
base = ["kubectl", "--kubeconfig", a.kubeconfig, "--request-timeout=15s"]


def call(args):
    r = subprocess.run(base + args, text=True, capture_output=True, timeout=25)
    if r.returncode:
        raise RuntimeError(r.stderr)
    return r.stdout


def get(kind, namespace=None):
    return json.loads(
        call((["-n", namespace] if namespace else []) + ["get", kind, "-o", "json"])
    )


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def save(name, data):
    (a.output / name).write_text(json.dumps(data, indent=2) + "\n")


def snapshot():
    x = {
        "at": stamp(),
        "resources": get("deployments,pdb,hpa,pods,endpointslices", "barofit"),
        "nodes": get("nodes"),
    }
    with (a.output / "timeline.jsonl").open("a") as f:
        f.write(json.dumps(x) + "\n")
    return x


if a.mode == "observe":
    start = time.time()
    while time.time() - start < a.seconds:
        x = snapshot()
        print(json.dumps({"at": x["at"], "phase": "observing"}), flush=True)
        time.sleep(5)
    save("result.json", {"phase": "observation-complete", "at": stamp()})
else:
    if not a.node or not a.probe or not a.probe.startswith("availability-"):
        raise SystemExit("--node and --probe availability-... are required")
    before = snapshot()
    allpods = json.loads(call(["get", "pods", "-A", "-o", "json"]))
    node = next(n for n in before["nodes"]["items"] if n["metadata"]["name"] == a.node)
    plan = preflight(node, before["nodes"], allpods, before["resources"])
    save("preflight.json", plan)
    key = "cluster-autoscaler.kubernetes.io/scale-down-disabled"
    previous = node["metadata"].get("annotations", {}).get(key)
    changed = False
    proc = None
    started = time.time()
    result = {
        "at": stamp(),
        "method": "kubectl drain: eviction API, no force, no grace override",
        "preflight": plan,
    }
    try:
        call(["annotate", "node", a.node, key + "=true", "--overwrite"])
        changed = True
        with (a.output / "drain.log").open("w") as log:
            proc = subprocess.Popen(
                base
                + [
                    "drain",
                    a.node,
                    "--ignore-daemonsets",
                    "--delete-emptydir-data",
                    "--timeout=" + str(a.seconds) + "s",
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
            )
            while proc.poll() is None:
                probe = get("pod/" + a.probe, "barofit-security-verification")
                if probe.get("status", {}).get("phase") != "Running":
                    raise RuntimeError(
                        "Load generator is unavailable; stop further eviction"
                    )
                completed = subprocess.run(
                    base
                    + [
                        "-n",
                        "barofit-security-verification",
                        "exec",
                        a.probe,
                        "-c",
                        "probe",
                        "--",
                        "test",
                        "-f",
                        "/results/done",
                    ],
                    capture_output=True,
                    timeout=25,
                )
                if completed.returncode == 0:
                    raise RuntimeError(
                        "Load generator ended during drain; restore scheduling and inspect results"
                    )
                snapshot()
                print(
                    json.dumps(
                        {
                            "phase": "draining",
                            "elapsedSeconds": round(time.time() - started, 1),
                        }
                    ),
                    flush=True,
                )
                if time.time() - started > a.seconds + 15:
                    raise TimeoutError("Drain deadline exceeded; restore scheduling")
                time.sleep(5)
            result["exitCode"] = proc.returncode
            result["elapsedSeconds"] = round(time.time() - started, 3)
            save("drained-state.json", snapshot())
            if proc.returncode:
                raise RuntimeError(
                    "PDB-respecting drain did not complete; see drain.log. No bypass attempted."
                )
            result["drainFinishedAt"] = stamp()
            while True:
                state = snapshot()
                deployments = [
                    d
                    for d in state["resources"]["items"]
                    if d["kind"] == "Deployment"
                    and d["metadata"]["name"]
                    in [
                        "gateway",
                        "identity-service",
                        "routine-service",
                        "workout-service",
                        "analytics-service",
                        "report-service",
                        "coach-service",
                    ]
                ]
                if all(
                    d.get("status", {}).get("readyReplicas", 0) >= d["spec"]["replicas"]
                    for d in deployments
                ):
                    result["replicasRecoveredBeforeUncordonAt"] = stamp()
                    result["recoveredBeforeUncordon"] = True
                    save("replicas-recovered-while-cordoned.json", state)
                    break
                if time.time() - started > a.seconds:
                    result["recoveredBeforeUncordon"] = False
                    raise TimeoutError(
                        "Evictions ended but full stable replicas did not recover off-node; this is not an N+1 pass"
                    )
                print(
                    json.dumps(
                        {
                            "phase": "waiting-off-node-recovery",
                            "elapsedSeconds": round(time.time() - started, 1),
                        }
                    ),
                    flush=True,
                )
                time.sleep(5)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)
        restored = False
        for attempt in range(3):
            try:
                call(["uncordon", a.node])
                restored = True
                break
            except Exception:
                time.sleep(2)
        result["uncordoned"] = restored
        if changed:
            call(
                [
                    "annotate",
                    "node",
                    a.node,
                    key + "=" + previous if previous is not None else key + "-",
                    "--overwrite",
                ]
            )
        result["finishedAt"] = stamp()
        save("result.json", result)
        if not restored:
            raise RuntimeError("Node scheduling restoration not confirmed")
    print(json.dumps(result), flush=True)
