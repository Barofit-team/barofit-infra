import importlib.util, pathlib, unittest, copy

r = pathlib.Path(__file__).resolve().parents[2]
s = importlib.util.spec_from_file_location(
    "environment", r / "scripts/terraform/check_environment.py"
)
m = importlib.util.module_from_spec(s)
s.loader.exec_module(m)


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.e = {
            "protection_rules": [
                {
                    "type": "required_reviewers",
                    "prevent_self_review": True,
                    "reviewers": [{"id": 1}],
                }
            ],
            "can_admins_bypass": False,
            "deployment_branch_policy": {
                "custom_branch_policies": True,
                "protected_branches": False,
            },
        }
        self.b = {"branch_policies": [{"name": "main", "type": "branch"}]}

    def test_independent_main_only_gate_passes(self):
        m.check(self.e, self.b)

    def test_missing_environment_protection_fails(self):
        with self.assertRaises(ValueError):
            m.check({}, self.b)

    def test_self_approval_fails(self):
        self.e["protection_rules"][0]["prevent_self_review"] = False
        with self.assertRaises(ValueError):
            m.check(self.e, self.b)

    def test_admin_bypass_fails(self):
        self.e["can_admins_bypass"] = True
        with self.assertRaises(ValueError):
            m.check(self.e, self.b)

    def test_extra_branch_or_tag_fails(self):
        for row in [{"name": "dev", "type": "branch"}, {"name": "main", "type": "tag"}]:
            with self.assertRaises(ValueError):
                m.check(self.e, {"branch_policies": [row]})


if __name__ == "__main__":
    unittest.main()
