import copy
import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "rds_rehearsal", ROOT / "scripts/recovery/rds_rehearsal.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class RehearsalSafetyTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            "target": "barofit-recovery-20261218002005",
            "source": "barofit-prod-postgres",
            "run": "20261218002005",
        }
        self.tags = [
            {"Key": key, "Value": value}
            for key, value in {
                "Environment": "verification",
                "ManagedBy": MODULE.OWNER,
                "RecoveryRun": self.manifest["run"],
                "SourceDB": self.manifest["source"],
            }.items()
        ]

    def test_owned_disposable_target_accepted(self):
        MODULE.assert_disposable(self.manifest, self.manifest["target"], self.tags)

    def test_production_identifier_rejected(self):
        with self.assertRaises(AssertionError):
            MODULE.assert_disposable(self.manifest, self.manifest["source"], self.tags)

    def test_prefix_alone_is_insufficient(self):
        with self.assertRaises(AssertionError):
            MODULE.assert_disposable(self.manifest, self.manifest["target"], [])

    def test_production_tag_rejected(self):
        tags = copy.deepcopy(self.tags)
        next(tag for tag in tags if tag["Key"] == "Environment")["Value"] = "prod"
        with self.assertRaises(AssertionError):
            MODULE.assert_disposable(self.manifest, self.manifest["target"], tags)

    def test_other_rehearsal_run_rejected(self):
        with self.assertRaises(AssertionError):
            MODULE.assert_disposable(
                self.manifest, "barofit-recovery-20261218002006", self.tags
            )

    def test_night_backup_window_rejected(self):
        self.assertFalse(MODULE.backup_window_in_business_hours("14:56-15:26"))

    def test_morning_backup_window_and_invalid_values(self):
        self.assertTrue(MODULE.backup_window_in_business_hours("00:30-01:00"))
        for window in ["24:00-24:30", "00:30-00:40", "23:00-00:00", "09:45-10:15"]:
            self.assertFalse(MODULE.backup_window_in_business_hours(window))

    def test_terraform_defaults_preserve_backups_and_require_final_snapshot(self):
        source = (
            ROOT / "infra/terraform/environments/prod/rds_variables.tf"
        ).read_text()
        for variable, value in [
            ("rds_backup_retention_period", "1"),
            ("rds_backup_window", '"00:30-01:00"'),
            ("rds_deletion_protection", "true"),
            ("rds_skip_final_snapshot", "false"),
        ]:
            block = source.split('variable "' + variable + '" {', 1)[1].split(
                'variable "', 1
            )[0]
            self.assertRegex(block, r"default\s*=\s*" + value)


if __name__ == "__main__":
    unittest.main()
