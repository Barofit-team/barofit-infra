#!/usr/bin/env python3
"""Controlled local faults; never breaks a production target or sends notifications."""
import argparse
import copy
import http.server
import json
import pathlib
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/timeout":
            time.sleep(9)
        status = 500 if self.path == "/error" else 200
        payload = (
            b'{"database":"ok"}'
            if self.path == "/grafana"
            else b'{"message":"invalid"}'
            if self.path == "/wrong-body"
            else b'{"id":"synthetic"}'
        )
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blackbox", required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    source = yaml.safe_load((ROOT / "infra/public-probes/blackbox.yml").read_text())
    with tempfile.TemporaryDirectory(prefix="barofit-public-probe-") as directory:
        temp = pathlib.Path(directory)
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=DNS:localhost,IP:127.0.0.1",
                "-keyout",
                str(temp / "key.pem"),
                "-out",
                str(temp / "cert.pem"),
            ],
            check=True,
            capture_output=True,
        )
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        tls_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(temp / "cert.pem", temp / "key.pem")
        tls_server.socket = context.wrap_socket(tls_server.socket, server_side=True)
        for item in [server, tls_server]:
            threading.Thread(target=item.serve_forever, daemon=True).start()
        config = copy.deepcopy(source)
        for name in ["api_json", "grafana_json"]:
            module = copy.deepcopy(source["modules"][name])
            module["http"]["tls_config"]["ca_file"] = str(temp / "cert.pem")
            config["modules"]["fixture_" + name] = module
        (temp / "config.yml").write_text(yaml.safe_dump(config))
        port = free_port()
        log = (temp / "exporter.log").open("w")
        process = subprocess.Popen(
            [
                args.blackbox,
                "--config.file=" + str(temp / "config.yml"),
                "--web.listen-address=127.0.0.1:" + str(port),
                "--log.prober=warn",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            for attempt in range(60):
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/-/healthy", timeout=1
                    ):
                        break
                except OSError:
                    time.sleep(0.1)
            http_base = f"http://127.0.0.1:{server.server_port}"
            https_base = f"https://127.0.0.1:{tls_server.server_port}"
            scenarios = [
                ("valid-api", https_base + "/ok", "fixture_api_json", 1),
                ("valid-grafana", https_base + "/grafana", "fixture_grafana_json", 1),
                ("http-500", https_base + "/error", "fixture_api_json", 0),
                (
                    "http-200-wrong-body",
                    https_base + "/wrong-body",
                    "fixture_api_json",
                    0,
                ),
                ("untrusted-certificate", https_base + "/ok", "api_json", 0),
                ("missing-tls", http_base + "/ok", "fixture_api_json", 0),
                (
                    "dns-nxdomain",
                    "https://barofit-probe-no-such-host.invalid",
                    "api_json",
                    0,
                ),
                (
                    "eight-second-timeout",
                    https_base + "/timeout",
                    "fixture_api_json",
                    0,
                ),
            ]
            rows = []
            for name, target, module, expected in scenarios:
                start = time.monotonic()
                query = urllib.parse.urlencode({"target": target, "module": module})
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/probe?" + query, timeout=12
                ) as response:
                    status = response.status
                    text = response.read().decode()
                metrics = {}
                for line in text.splitlines():
                    match = re.fullmatch(
                        r"(probe_success|probe_duration_seconds|probe_http_status_code|probe_failed_due_to_regex) ([^ ]+)",
                        line,
                    )
                    if match:
                        metrics[match[1]] = float(match[2])
                success = metrics.get("probe_success")
                row = {
                    "case": name,
                    "expectedProbeSuccess": expected,
                    "probeSuccess": success,
                    "exporterHttpStatus": status,
                    "targetHttpStatus": metrics.get("probe_http_status_code"),
                    "durationMs": round((time.monotonic() - start) * 1000, 2),
                    "passed": success == expected,
                }
                rows.append(row)
                print(name + ": " + ("PASS" if row["passed"] else "FAIL"), flush=True)
            result = {
                "controlledLocalTests": True,
                "productionFaultInjected": False,
                "notificationsSent": False,
                "cases": rows,
                "passed": sum(row["passed"] for row in rows),
                "total": len(rows),
                "faultCases": 6,
                "testCaUsedOnlyInFixtureModules": True,
            }
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2))
            if result["passed"] != result["total"]:
                raise SystemExit("Local probe validation failed")
        finally:
            process.terminate()
            process.wait(timeout=5)
            log.close()
            server.shutdown()
            tls_server.shutdown()


if __name__ == "__main__":
    main()
