#!/usr/bin/env python3
"""Render isolated, unauthenticated mesh traffic. No production URLs accepted."""
import argparse, json

p = argparse.ArgumentParser()
p.add_argument("--duration", default="20m")
p.add_argument("--name", default="pd-probe")
a = p.parse_args()
script = """import http from 'k6/http';
import { Counter } from 'k6/metrics';
const releases = new Counter('release_responses');
export const options = {scenarios:{probe:{executor:'constant-arrival-rate',rate:20,timeUnit:'1s',duration:DURATION,preAllocatedVUs:10,maxVUs:50}},summaryTrendStats:['avg','min','max','p(95)','p(99)']};
export default function(){const r=http.get('http://pd-demo-entry:8080/',{timeout:'10s'});releases.add(1,{release:r.headers['X-Barofit-Release']||'unknown',status:String(r.status)});}
export function handleSummary(data){return {'/results/summary.json':JSON.stringify(data,null,2)};}
""".replace(
    "DURATION", json.dumps(a.duration)
)
labels = {
    "app": a.name,
    "barofit.io/progressive-demo": "true",
    "sidecar.istio.io/inject": "true",
    "service.istio.io/canonical-name": "barofit-canary-probe",
    "service.istio.io/canonical-revision": a.name,
}
container = {
    "name": "probe",
    "image": "grafana/k6:2.2.0@sha256:9bd01d6941fca969cb61bb57d2da5ee9b385fe2aa8881df3798c196564d6ace6",
    "command": [
        "sh",
        "-c",
        'k6 run --out json=/results/requests.json /scripts/probe.js; result=$?; echo "$result" > /results/exit-code; sleep 180; exit "$result"',
    ],
    "resources": {
        "requests": {"cpu": "100m", "memory": "64Mi"},
        "limits": {"cpu": "500m", "memory": "256Mi"},
    },
    "securityContext": {
        "privileged": False,
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
        "runAsUser": 12345,
        "runAsNonRoot": True,
    },
    "volumeMounts": [
        {"name": "script", "mountPath": "/scripts", "readOnly": True},
        {"name": "results", "mountPath": "/results"},
        {"name": "tmp", "mountPath": "/tmp"},
    ],
}
cm = {
    "apiVersion": "v1",
    "kind": "ConfigMap",
    "metadata": {"name": a.name, "namespace": "barofit-security-verification"},
    "data": {"probe.js": script},
}
pod = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {
        "name": a.name,
        "namespace": "barofit-security-verification",
        "labels": labels,
    },
    "spec": {
        "restartPolicy": "Never",
        "automountServiceAccountToken": False,
        "securityContext": {"fsGroup": 12345},
        "containers": [container],
        "volumes": [
            {"name": "script", "configMap": {"name": a.name}},
            {"name": "results", "emptyDir": {}},
            {"name": "tmp", "emptyDir": {}},
        ],
    },
}
print(json.dumps({"apiVersion": "v1", "kind": "List", "items": [cm, pod]}, indent=2))
