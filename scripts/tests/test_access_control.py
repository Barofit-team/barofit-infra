import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/security"))
from render_access_policies import MATRIX, TARGET, policies, render


class AccessControlTests(unittest.TestCase):
    def setUp(self):
        self.matrix = json.loads(MATRIX.read_text())
        self.policies = policies(self.matrix, "barofit")

    def test_generated_source_matches_reviewed_matrix(self):
        self.assertEqual(render(), TARGET.read_text())

    def test_all_declared_callers_and_only_these_callers_reach_backends(self):
        for source, spec in self.matrix["services"].items():
            for destination in self.matrix["services"]:
                if source == destination or destination == "gateway":
                    continue
                target = next(
                    p
                    for p in self.policies
                    if p["metadata"]["name"].endswith("-" + destination)
                )
                sources = [
                    v
                    for rule in target["spec"]["ingress"]
                    for peer in rule["from"]
                    for e in peer.get("podSelector", {}).get("matchExpressions", [])
                    for v in e["values"]
                ]
                allowed = any(source + "-service" == s or source == s for s in sources)
                self.assertEqual(
                    destination in spec["calls"], allowed, (source, destination)
                )

    def test_no_empty_peers_or_namespace_wide_deny(self):
        for policy in self.policies:
            self.assertTrue(policy["spec"]["podSelector"].get("matchExpressions"))
            for direction, key in [("ingress", "from"), ("egress", "to")]:
                for rule in policy["spec"][direction]:
                    self.assertTrue(rule[key])
                    self.assertTrue(rule["ports"])
                    for peer in rule[key]:
                        self.assertTrue(peer)
                        if "namespaceSelector" in peer:
                            self.assertTrue(
                                peer["namespaceSelector"].get("matchLabels")
                            )

    def test_external_https_cannot_reach_imds_or_private_services(self):
        import ipaddress

        for p in self.policies:
            for rule in p["spec"]["egress"]:
                for peer in rule["to"]:
                    block = peer.get("ipBlock", {})
                    if block.get("cidr") != "0.0.0.0/0":
                        continue
                    self.assertEqual([443], [port["port"] for port in rule["ports"]])
                    for address in [
                        "169.254.169.254",
                        "10.20.11.1",
                        "172.20.0.1",
                        "192.168.1.1",
                        "127.0.0.1",
                    ]:
                        self.assertTrue(
                            any(
                                ipaddress.ip_address(address) in ipaddress.ip_network(c)
                                for c in block["except"]
                            )
                        )

    def test_database_and_pod_identity_are_service_scoped(self):
        for p in self.policies:
            service = p["metadata"]["name"].removeprefix("barofit-access-")
            ports = [
                port["port"] for rule in p["spec"]["egress"] for port in rule["ports"]
            ]
            self.assertEqual(service != "gateway", 5432 in ports)
            self.assertEqual(service == "identity", 80 in ports)


if __name__ == "__main__":
    unittest.main()
