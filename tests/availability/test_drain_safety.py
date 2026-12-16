import copy, importlib.util, pathlib, unittest

p = pathlib.Path(__file__).resolve().parents[2] / "scripts/availability/safety.py"
spec = importlib.util.spec_from_file_location("availability_safety", p)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class DrainSafety(unittest.TestCase):
    def setUp(self):
        self.node = {
            "metadata": {"name": "target"},
            "spec": {},
            "status": {
                "conditions": [{"type": "Ready", "status": "True"}],
                "allocatable": {"pods": "17"},
            },
        }
        other = copy.deepcopy(self.node)
        other["metadata"]["name"] = "other"
        self.nodes = {"items": [self.node, other]}
        self.pods = {
            "items": [
                {
                    "metadata": {
                        "namespace": "barofit",
                        "name": "workout-test",
                        "labels": {"app.kubernetes.io/name": "workout-service"},
                        "ownerReferences": [{"kind": "ReplicaSet"}],
                    },
                    "spec": {"nodeName": "target"},
                    "status": {"phase": "Running"},
                }
            ]
        }
        names = [
            "gateway",
            "identity-service",
            "routine-service",
            "workout-service",
            "analytics-service",
            "report-service",
            "coach-service",
        ]
        self.resources = {
            "items": sum(
                (
                    [
                        {
                            "kind": "Deployment",
                            "metadata": {"name": n},
                            "status": {"readyReplicas": 2},
                        },
                        {
                            "kind": "PodDisruptionBudget",
                            "metadata": {"name": n},
                            "status": {"disruptionsAllowed": 1},
                        },
                    ]
                    for n in names
                ),
                [],
            )
        }

    def check_plan(self):
        return module.preflight(self.node, self.nodes, self.pods, self.resources)

    def test_valid_capacity_is_counted(self):
        self.assertEqual(self.check_plan()["freeSlotsElsewhere"], 17)

    def test_existing_cordon_not_owned(self):
        self.node["spec"]["unschedulable"] = True
        with self.assertRaises(ValueError):
            self.check_plan()

    def test_pvc_prevents_drain(self):
        self.pods["items"][0]["spec"]["volumes"] = [
            {"name": "db", "persistentVolumeClaim": {"claimName": "x"}}
        ]
        with self.assertRaises(ValueError):
            self.check_plan()

    def test_generator_not_evicted(self):
        self.pods["items"][0]["metadata"]["labels"][
            "barofit.io/purpose"
        ] = "availability-verification"
        with self.assertRaises(ValueError):
            self.check_plan()

    def test_insufficient_slots_blocks_before_cordon(self):
        self.nodes["items"][1]["status"]["allocatable"]["pods"] = "0"
        with self.assertRaises(ValueError):
            self.check_plan()

    def test_no_pdb_cannot_pass(self):
        self.resources["items"] = [
            x for x in self.resources["items"] if x["kind"] != "PodDisruptionBudget"
        ]
        with self.assertRaises(ValueError):
            self.check_plan()

    def test_one_ready_replica_blocks(self):
        self.resources["items"][0]["status"]["readyReplicas"] = 1
        with self.assertRaises(ValueError):
            self.check_plan()

    def test_no_allowed_disruption_blocks(self):
        self.resources["items"][1]["status"]["disruptionsAllowed"] = 0
        with self.assertRaises(ValueError):
            self.check_plan()


if __name__ == "__main__":
    unittest.main()
