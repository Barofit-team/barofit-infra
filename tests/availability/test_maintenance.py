import os, pathlib, subprocess, unittest, yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
HELM = os.environ.get("HELM", "helm")


def render(env="prod", extra=None):
    args = [
        HELM,
        "template",
        "barofit",
        str(ROOT / "infra/umbrella"),
        "-n",
        "barofit",
        "-f",
        str(ROOT / f"infra/values-ecr-{env}.yaml"),
    ]
    for k, v in (extra or {}).items():
        args += ["--set-string", f"{k}={v}"]
    return subprocess.run(args, text=True, capture_output=True)


class Maintenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = render()
        assert r.returncode == 0, r.stderr
        cls.docs = [x for x in yaml.safe_load_all(r.stdout) if x]

    def obj(self, kind, name):
        return next(
            x for x in self.docs if x["kind"] == kind and x["metadata"]["name"] == name
        )

    def test_budgets_protect_only_stable_pods(self):
        budgets = [x for x in self.docs if x["kind"] == "PodDisruptionBudget"]
        self.assertEqual(len(budgets), 7)
        for p in budgets:
            name = p["metadata"]["name"]
            selector = p["spec"]["selector"]["matchLabels"]
            self.assertEqual(p["spec"]["minAvailable"], 1)
            self.assertEqual(p["spec"]["unhealthyPodEvictionPolicy"], "AlwaysAllow")
            stable = self.obj("Deployment", name)["spec"]["template"]["metadata"][
                "labels"
            ]
            self.assertTrue(all(stable.get(k) == v for k, v in selector.items()))
            if name != "gateway":
                canary = self.obj("Deployment", name + "-canary")["spec"]["template"][
                    "metadata"
                ]["labels"]
                self.assertFalse(all(canary.get(k) == v for k, v in selector.items()))

    def test_gateway_stays_redundant(self):
        hpa = self.obj("HorizontalPodAutoscaler", "gateway")["spec"]
        self.assertEqual(hpa["minReplicas"], 2)
        self.assertGreaterEqual(hpa["maxReplicas"], 2)
        strategy = self.obj("Deployment", "gateway")["spec"]["strategy"][
            "rollingUpdate"
        ]
        self.assertEqual(strategy, {"maxSurge": 1, "maxUnavailable": 0})

    def test_critical_replicas_cannot_share_node(self):
        for name in ["gateway", "workout-service"]:
            spec = self.obj("Deployment", name)["spec"]["template"]["spec"]
            rules = spec["affinity"]["podAntiAffinity"][
                "requiredDuringSchedulingIgnoredDuringExecution"
            ]
            self.assertEqual(rules[0]["topologyKey"], "kubernetes.io/hostname")

    def test_shutdown_budget_includes_prestop(self):
        for name in ["gateway", "workout-service"]:
            spec = self.obj("Deployment", name)["spec"]["template"]["spec"]
            self.assertEqual(
                spec["containers"][0]["lifecycle"]["preStop"]["sleep"]["seconds"], 10
            )
            self.assertGreaterEqual(spec["terminationGracePeriodSeconds"], 60)
        args = self.obj("Deployment", "gateway")["spec"]["template"]["spec"][
            "containers"
        ][0]["args"]
        self.assertIn("worker_shutdown_timeout 40s;", args[-1])
        data = self.obj("ConfigMap", "workout-service-config")["data"]
        self.assertEqual(data["SERVER_SHUTDOWN"], "graceful")
        self.assertEqual(data["SPRING_LIFECYCLE_TIMEOUT_PER_SHUTDOWN_PHASE"], "30s")

    def test_every_stable_backend_waits_for_endpoint_propagation(self):
        names = [
            "gateway",
            "workout-service",
            "routine-service",
            "identity-service",
            "analytics-service",
            "report-service",
            "coach-service",
        ]
        for name in names:
            d = self.obj("Deployment", name)
            self.assertEqual(
                d["spec"]["template"]["spec"]["terminationGracePeriodSeconds"], 75
            )
            self.assertEqual(
                d["spec"]["template"]["spec"]["containers"][0]["lifecycle"]["preStop"][
                    "sleep"
                ]["seconds"],
                10,
            )
        self.assertEqual(
            [
                int(
                    self.obj("Deployment", n)["metadata"]["annotations"][
                        "argocd.argoproj.io/sync-wave"
                    ]
                )
                for n in names
            ],
            [10, 20, 30, 40, 50, 60, 70],
        )

    def test_db_connection_cap_is_unchanged(self):
        self.assertEqual(
            self.obj("ConfigMap", "barofit-database-connection-budget")["data"][
                "maxApplicationConnections"
            ],
            "60",
        )

    def test_single_replica_is_rejected_when_protected(self):
        for name in ["gateway", "workout", "identity"]:
            r = render(extra={f"{name}.autoscaling.minReplicas": 1})
            self.assertNotEqual(r.returncode, 0)

    def test_dev_defaults_are_not_changed(self):
        r = render("dev")
        self.assertEqual(r.returncode, 0, r.stderr)
        docs = [x for x in yaml.safe_load_all(r.stdout) if x]
        self.assertFalse(any(x["kind"] == "PodDisruptionBudget" for x in docs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
