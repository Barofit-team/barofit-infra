import json, os, pathlib, subprocess, unittest, yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
HELM = os.environ.get("HELM", "helm")
CHART = str(ROOT / "infra/progressive-delivery/chart")


def render(namespace="barofit-security-verification", **values):
    args = [HELM, "template", "pd-demo", CHART, "-n", namespace]
    for k, v in values.items():
        args += ["--set-string", f"{k}={v}"]
    return subprocess.run(args, capture_output=True, text=True)


class CanarySafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = render()
        assert r.returncode == 0, r.stderr
        cls.docs = [x for x in yaml.safe_load_all(r.stdout) if x]

    def obj(self, kind, name=None):
        return next(
            x
            for x in self.docs
            if x["kind"] == kind and (name is None or x["metadata"]["name"] == name)
        )

    def test_namespace_isolation(self):
        for ns in ("barofit", "default", "monitoring"):
            with self.subTest(ns=ns):
                self.assertNotEqual(render(ns).returncode, 0)

    def test_invalid_limits_fail(self):
        for k, v in [
            ("analysis.count", "0"),
            ("analysis.count", "2"),
            ("analysis.minRequests", "0"),
            ("analysis.maxErrorRatio", "0"),
            ("analysis.maxErrorRatio", "1"),
            ("analysis.maxP95Milliseconds", "0"),
            ("image", "nginx:latest"),
            ("revision", "unretained"),
        ]:
            with self.subTest(k=k, v=v):
                self.assertNotEqual(render(**{k: v}).returncode, 0)

    def test_rollback_configuration_retained(self):
        for rev in ("baseline", "good-v2", "error-v3", "slow-v4", "nodata-v5"):
            r = render(revision=rev)
            self.assertEqual(r.returncode, 0, r.stderr)
            ds = [x for x in yaml.safe_load_all(r.stdout) if x]
            cms = {x["metadata"]["name"] for x in ds if x["kind"] == "ConfigMap"}
            self.assertEqual(len(cms), 5)
            self.assertIn("pd-demo-good-v2", cms)

    def test_progressive_steps_require_analysis(self):
        steps = self.obj("Rollout")["spec"]["strategy"]["canary"]["steps"]
        self.assertEqual([steps[i]["setWeight"] for i in (0, 3, 6)], [10, 50, 100])
        for i in (0, 3, 6):
            self.assertEqual(steps[i + 1]["pause"]["duration"], "60s")
            self.assertIn("analysis", steps[i + 2])

    def test_missing_data_does_not_pass(self):
        for m in self.obj("AnalysisTemplate")["spec"]["metrics"]:
            self.assertIn("len(result) == 1", m["successCondition"])
            self.assertIn("!isNaN(result[0])", m["successCondition"])
            self.assertIn("len(result) != 1", m["failureCondition"])
            self.assertEqual(m["failureLimit"], 0)
            self.assertEqual(m["count"], 3)

    def test_source_and_revision_scope(self):
        for m in self.obj("AnalysisTemplate")["spec"]["metrics"]:
            q = m["provider"]["prometheus"]["query"]
            for text in (
                'reporter="source"',
                'source_canonical_service="barofit-canary-probe"',
                'destination_canonical_revision="{{args.revision}}"',
                'destination_service_name="{{args.canary-service}}"',
            ):
                self.assertIn(text, q)

    def test_readiness_cannot_mask_bad_release(self):
        conf = self.obj("ConfigMap", "pd-demo-error-v3")["data"]["default.conf"]
        self.assertIn("location = /readyz { return 200", conf)
        self.assertIn("return 503", conf)

    def test_no_public_or_business_routing(self):
        self.assertFalse(any(x["kind"] in ("Ingress", "Gateway") for x in self.docs))
        self.assertEqual(self.obj("VirtualService")["spec"]["gateways"], ["mesh"])
        self.assertEqual(
            self.obj("Service", "pd-demo-entry")["spec"]["selector"],
            {"barofit.io/no-direct-endpoints": "true"},
        )

    def test_mesh_probe_target(self):
        r = subprocess.run(
            ["python3", str(ROOT / "scripts/progressive-delivery/render_probe.py")],
            capture_output=True,
            text=True,
            check=True,
        )
        docs = json.loads(r.stdout)["items"]
        script = docs[0]["data"]["probe.js"]
        self.assertIn("http://pd-demo-entry:8080/", script)
        self.assertNotIn("api.barofit.cloud", script)
        self.assertEqual(
            docs[1]["metadata"]["labels"]["service.istio.io/canonical-name"],
            "barofit-canary-probe",
        )

    def test_custom_rollout_cannot_skip_policy_gate(self):
        import tempfile

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as manifest:
            manifest.write(render().stdout)
            manifest.flush()
            output = subprocess.check_output(
                [
                    os.environ.get("PYTHON_FOR_YAML", __import__("sys").executable),
                    str(ROOT / "scripts/progressive-delivery/policy_workloads.py"),
                    manifest.name,
                ],
                text=True,
            )
        docs = list(yaml.safe_load_all(output))
        self.assertEqual([x["kind"] for x in docs], ["Namespace", "Pod", "Pod"])
        self.assertTrue(
            all(
                x["metadata"].get("namespace") == "barofit-security-verification"
                for x in docs[1:]
            )
        )

    def test_controller_does_not_watch_business_namespace(self):
        c = yaml.safe_load(
            (ROOT / "infra/progressive-delivery/controller-values.yaml").read_text()
        )
        self.assertFalse(c["clusterInstall"])
        self.assertFalse(c["createClusterAggregateRoles"])
        self.assertIn(
            "--namespace=barofit-security-verification", c["controller"]["extraArgs"]
        )
        rb = list(
            yaml.safe_load_all(
                (
                    ROOT / "infra/progressive-delivery/controller-target-rbac.yaml"
                ).read_text()
            )
        )
        self.assertTrue(
            all(
                x["metadata"]["namespace"] == "barofit-security-verification"
                for x in rb
            )
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
