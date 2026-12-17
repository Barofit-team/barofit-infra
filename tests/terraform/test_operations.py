import importlib.util, pathlib, time, unittest, json
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "operations", ROOT / "scripts/terraform/operations.py"
)
op = importlib.util.module_from_spec(spec)
spec.loader.exec_module(op)


def resource(actions=("update",), **overrides):
    x = {
        "address": "aws_cloudwatch_log_group.verification",
        "type": "aws_cloudwatch_log_group",
        "mode": "managed",
        "change": {
            "actions": list(actions),
            "before": {
                "name": op.LOG_NAME,
                "retention_in_days": 7,
                "tags": {"VerificationState": "drifted"},
            },
            "after": {
                "name": op.LOG_NAME,
                "retention_in_days": 7,
                "tags": {"VerificationState": "approved"},
            },
        },
    }
    x.update(overrides)
    return x


class OperationsTests(unittest.TestCase):
    def test_redaction_excludes_secrets_in_before_and_after(self):
        x = resource()
        x["change"]["before"]["password"] = "SECRET_OLD"
        x["change"]["after"]["password"] = "SECRET_NEW"
        s = op.summarize({"resource_changes": [x]})
        self.assertNotIn("SECRET_", json.dumps(s))
        self.assertEqual(s["actionableChangeCount"], 1)

    def test_computed_state_change_is_not_actionable(self):
        p = {
            "resource_changes": [],
            "resource_drift": [
                {
                    "address": "aws_db_instance.main",
                    "change": {
                        "actions": ["update"],
                        "before": {"latest_restorable_time": "old"},
                        "after": {"latest_restorable_time": "new"},
                    },
                }
            ],
        }
        s = op.summarize(p)
        self.assertEqual(s["actionableChangeCount"], 0)
        self.assertEqual(s["observedStateDifferenceCount"], 1)

    def test_noop_and_data_reads_are_excluded(self):
        self.assertEqual(
            op.summarize(
                {
                    "resource_changes": [
                        resource(("no-op",)),
                        resource(("read",)),
                        resource(mode="data"),
                    ]
                }
            )["actionableChangeCount"],
            0,
        )

    def test_valid_create_and_update_allowed(self):
        for a in [("create",), ("update",)]:
            op.guard_verification({"resource_changes": [resource(a)]})

    def test_delete_and_replacement_rejected(self):
        for a in [("delete",), ("delete", "create"), ("create", "delete")]:
            with self.assertRaises(ValueError):
                op.guard_verification({"resource_changes": [resource(a)]})

    def test_production_resource_rejected(self):
        with self.assertRaises(ValueError):
            op.guard_verification(
                {
                    "resource_changes": [
                        resource(address="aws_db_instance.main", type="aws_db_instance")
                    ]
                }
            )

    def test_same_address_wrong_type_rejected(self):
        with self.assertRaises(ValueError):
            op.guard_verification({"resource_changes": [resource(type="aws_iam_role")]})

    def test_wrong_log_group_and_retention_rejected(self):
        for key, value in [("name", "/production"), ("retention_in_days", 0)]:
            x = resource()
            x["change"]["after"][key] = value
            with self.assertRaises(ValueError):
                op.guard_verification({"resource_changes": [x]})

    def test_unreviewed_marker_rejected(self):
        x = resource()
        x["change"]["after"]["tags"]["VerificationState"] = "unapproved"
        with self.assertRaises(ValueError):
            op.guard_verification({"resource_changes": [x]})

    def saved(self, **kwargs):
        source = "a" * 40
        d = {
            "stack": "verification",
            "source": source,
            "latest": source,
            "created": time.time() - 10,
            "key": f"operations/plans/verification/123/{source}/plan.tfplan",
            "run_id": "123",
        }
        d.update(kwargs)
        return op.guard_saved(**d)

    def test_valid_saved_plan_context(self):
        self.saved()

    def test_full_prod_apply_not_enabled(self):
        with self.assertRaises(ValueError):
            self.saved(stack="prod")

    def test_stale_source_rejected(self):
        with self.assertRaises(ValueError):
            self.saved(latest="b" * 40)

    def test_expired_and_future_time_rejected(self):
        for t in [time.time() - 3601, time.time() + 100, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                self.saved(created=t)

    def test_foreign_run_key_rejected(self):
        with self.assertRaises(ValueError):
            self.saved(run_id="999")

    def test_plan_path_traversal_rejected(self):
        with self.assertRaises(ValueError):
            self.saved(key="operations/plans/verification/123/../../prod.tfstate")

    def test_workflow_does_not_upload_raw_plan(self):
        s = (ROOT / ".github/workflows/terraform-operations.yml").read_text()
        self.assertNotIn("pull_request_target", s)
        self.assertIn("environment: terraform-verification", s)
        self.assertIn("head.repo.full_name == github.repository", s)
        paths = [x.strip() for x in s.splitlines() if x.strip().startswith("path:")]
        self.assertTrue(paths)
        self.assertTrue(
            all(
                ".json" in x and ".tfplan" not in x and ".tfstate" not in x
                for x in paths
            )
        )

    def test_apply_protection_recheck_is_in_apply_job(self):
        text = (ROOT / ".github/workflows/terraform-operations.yml").read_text()
        plan, apply = text.split("\n  apply:\n", 1)
        self.assertNotIn("name: Recheck approval protection", plan)
        self.assertIn("name: Recheck approval protection", apply)
        self.assertLess(
            apply.index("name: Recheck approval protection"),
            apply.index("uses: aws-actions/configure-aws-credentials"),
        )

    def test_default_branch_scheduler_never_requests_aws_or_apply(self):
        text = (ROOT / ".github/workflows/terraform-operations.yml").read_text()
        controller = text.split("\n  scheduled-dispatch:\n", 1)[1]
        self.assertNotIn("configure-aws-credentials", controller)
        self.assertNotIn("id-token: write", controller)
        self.assertIn("'ref':'main'", controller)
        self.assertIn("'apply':'false'", controller)
        self.assertIn("'drift':'true'", controller)


if __name__ == "__main__":
    unittest.main()
