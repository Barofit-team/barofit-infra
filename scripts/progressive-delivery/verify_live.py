#!/usr/bin/env python3
"""Run isolated EKS release checks, retaining raw controller and metrics evidence."""
import argparse, datetime, json, os, pathlib, subprocess, time, urllib.parse, urllib.request

p = argparse.ArgumentParser()
p.add_argument("--kubeconfig", required=True)
p.add_argument("--helm", default="helm")
p.add_argument("--output", required=True)
p.add_argument(
    "--start-at",
    choices=["good-v2", "error-v3", "slow-v4", "nodata-v5"],
    default="good-v2",
)
a = p.parse_args()
root = pathlib.Path(__file__).resolve().parents[2]
out = pathlib.Path(a.output)
out.mkdir(parents=True, exist_ok=True)
ns = "barofit-security-verification"
base = ["kubectl", "--kubeconfig", a.kubeconfig, "-n", ns]


def cmd(args):
    r = subprocess.run(args, text=True, capture_output=True, timeout=45)
    if r.returncode:
        raise RuntimeError(r.stderr or r.stdout)
    return r.stdout


def get(resource):
    return json.loads(cmd(base + ["get", resource, "-o", "json"]))


def save(name, data):
    (out / name).write_text(json.dumps(data, indent=2) + "\n")


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def sample():
    data = {
        "at": now(),
        "rollout": get("rollout/pd-demo"),
        "routes": get("virtualservice/pd-demo-routes"),
        "analysis": get("analysisruns"),
        "pods": get("pods"),
    }
    with (out / "timeline.jsonl").open("a") as f:
        f.write(json.dumps(data) + "\n")
    return data


results = (
    json.loads((out / "results.json").read_text())
    if (out / "results.json").exists()
    else []
)
cases = [
    ("good-v2", "Healthy"),
    ("error-v3", "Degraded"),
    ("slow-v4", "Degraded"),
    ("nodata-v5", "Degraded"),
]
stable_revision = (
    "good-v2"
    if any(x["revision"] == "good-v2" and x["phase"] == "Healthy" for x in results)
    else "baseline"
)
before = sample()
if before["rollout"].get("status", {}).get("phase") != "Healthy":
    raise SystemExit(
        "Restore the isolated Rollout to its last healthy stable revision before running/restarting verification"
    )
if (
    a.start_at == "good-v2"
    and before["rollout"]["spec"]["template"]["metadata"]["labels"]["version"]
    != "baseline"
):
    raise SystemExit(
        "Fresh verification must start from baseline; use an explicit --start-at only for a documented resume"
    )
try:
    for revision, expected in cases[[x[0] for x in cases].index(a.start_at) :]:
        if revision == "nodata-v5":
            for file in ("summary.json", "requests.json", "exit-code"):
                r = subprocess.run(
                    base
                    + [
                        "exec",
                        "pd-probe",
                        "-c",
                        "probe",
                        "--",
                        "cat",
                        "/results/" + file,
                    ],
                    capture_output=True,
                    timeout=30,
                )
                if r.returncode == 0:
                    (out / ("probe-" + file)).write_bytes(r.stdout)
            cmd(base + ["delete", "pod", "pd-probe", "--wait=true", "--timeout=40s"])
            time.sleep(20)
        start = time.time()
        started = now()
        print(
            json.dumps({"event": "start", "revision": revision, "at": started}),
            flush=True,
        )
        text = cmd(
            [
                a.helm,
                "upgrade",
                "pd-demo",
                str(root / "infra/progressive-delivery/chart"),
                "--kubeconfig",
                a.kubeconfig,
                "-n",
                ns,
                "--set-string",
                "revision=" + revision,
            ]
        )
        (out / (revision + "-helm.txt")).write_text(text)
        generation = None
        last = None
        while time.time() - start < 570:
            last = sample()
            r = last["rollout"]
            generation = r["metadata"]["generation"]
            s = r.get("status", {})
            phase = s.get("phase")
            analyses = [
                x
                for x in last["analysis"]["items"]
                if any(
                    y.get("name") == "revision" and y.get("value") == revision
                    for y in x["spec"].get("args", [])
                )
            ]
            if (
                s.get("observedGeneration") == str(generation)
                or s.get("observedGeneration") == generation
            ):
                if phase in ("Healthy", "Degraded") and analyses:
                    break
            time.sleep(5)
        save(revision + "-final.json", last)
        result = {
            "revision": revision,
            "start": started,
            "end": now(),
            "elapsedSeconds": round(time.time() - start, 3),
            "expected": expected,
            "phase": last["rollout"].get("status", {}).get("phase"),
        }
        matching_runs = [
            run
            for run in last["analysis"]["items"]
            if any(
                arg.get("name") == "revision" and arg.get("value") == revision
                for arg in run["spec"].get("args", [])
            )
        ]
        if (
            expected == "Healthy"
            and len(
                [
                    run
                    for run in matching_runs
                    if run.get("status", {}).get("phase") == "Successful"
                ]
            )
            != 3
        ):
            raise RuntimeError(
                "Three successful automatic stage analyses were not confirmed"
            )
        if expected == "Degraded":
            weights = {
                route["destination"]["host"]: route["weight"]
                for route in last["routes"]["spec"]["http"][0]["route"]
            }
            if not last["rollout"]["status"].get("abort") or weights != {
                "pd-demo-stable": 100,
                "pd-demo-canary": 0,
            }:
                raise RuntimeError(
                    "Automatic abort and stable traffic restoration were not confirmed"
                )
            if not any(
                run.get("status", {}).get("phase") == "Failed" for run in matching_runs
            ):
                raise RuntimeError(
                    "No metric-driven failure found; do not count infrastructure/preparation failure as a passed negative test"
                )
        if result["phase"] != expected:
            raise RuntimeError(
                "Unexpected release result; inspect raw evidence before continuing"
            )
        result["validated"] = True
        results.append(result)
        save("results.json", results)
        print(json.dumps(result), flush=True)
        if revision == "good-v2":
            stable_revision = "good-v2"
        time.sleep(35)
finally:
    # Restore an already healthy stable template; never manually promote a failed candidate.
    cmd(
        [
            a.helm,
            "upgrade",
            "pd-demo",
            str(root / "infra/progressive-delivery/chart"),
            "--kubeconfig",
            a.kubeconfig,
            "-n",
            ns,
            "--set-string",
            "revision=" + stable_revision,
        ]
    )
    deadline = time.time() + 90
    while True:
        restored = sample()
        status = restored["rollout"].get("status", {})
        if status.get("phase") == "Healthy" and str(
            status.get("observedGeneration")
        ) == str(restored["rollout"]["metadata"]["generation"]):
            save("restored.json", restored)
            break
        if time.time() > deadline:
            raise RuntimeError(
                "Stable restoration not confirmed; inspect isolated rollout"
            )
        time.sleep(3)
