import importlib.util
import json
import pathlib
import unittest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "infra/public-probes"
SPEC = importlib.util.spec_from_file_location(
    "rules", ROOT / "scripts/observability/generate_public_probe_rules.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class ProbeConfigurationTests(unittest.TestCase):
    def test_generated_rules_match_settings(self):
        for name, value in MODULE.generate().items():
            self.assertEqual(json.loads((CHART / "rules" / name).read_text()), value)

    def test_https_validation_never_disabled(self):
        modules = yaml.safe_load((CHART / "blackbox.yml").read_text())["modules"]
        for module in modules.values():
            http = module["http"]
            self.assertFalse(http["tls_config"]["insecure_skip_verify"])
            self.assertTrue(http["fail_if_not_ssl"])
            self.assertEqual(http["valid_status_codes"], [200])
            self.assertFalse(http["follow_redirects"])
            self.assertTrue(http["fail_if_body_not_matches_regexp"])

    def test_no_additional_dashboard_created(self):
        dashboards = list((ROOT / "infra/monitoring/dashboards").glob("*.json"))
        self.assertEqual(len(dashboards), 4)
        services = json.loads(
            (ROOT / "infra/monitoring/dashboards/barofit-services.json").read_text()
        )
        self.assertEqual(services["uid"], "barofit-services")
        self.assertTrue(any("커버리지" in p.get("title", "") for p in services["panels"]))
        identifiers = [panel["id"] for panel in services["panels"]]
        self.assertEqual(len(identifiers), len(set(identifiers)))

    def test_monitoring_discovery_and_exporter_security(self):
        values = yaml.safe_load((CHART / "values.yaml").read_text())
        self.assertEqual(values["prometheusRelease"], "monitoring")
        self.assertIn("@sha256:", values["image"])
        workload = (CHART / "templates/workload.yaml").read_text()
        self.assertIn("automountServiceAccountToken: false", workload)
        self.assertIn("capabilities: {drop: [ALL]}", workload)
        self.assertNotIn("kind: Ingress", workload)


if __name__ == "__main__":
    unittest.main()
