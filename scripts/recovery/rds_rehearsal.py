#!/usr/bin/env python3
"""Private RDS PITR rehearsal. Never switches production endpoints or reads passwords."""
import argparse
import datetime
import json
import pathlib
import re
import subprocess

OWNER = "barofit-recovery-rehearsal"
TARGET_PATTERN = re.compile(r"^barofit-recovery-[0-9]{14}$")


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def assert_disposable(manifest, identifier, tags):
    """Require both the exact run identifier and AWS-side ownership, not just a prefix."""
    checks = [
        (bool(TARGET_PATTERN.fullmatch(identifier)), "Not a rehearsal identifier"),
        (identifier == manifest["target"], "Run identifier mismatch"),
        (identifier != manifest["source"], "Never delete the source database"),
    ]
    values = {tag["Key"]: tag["Value"] for tag in tags}
    checks.extend(
        [
            (values.get("ManagedBy") == OWNER, "Rehearsal ownership missing"),
            (
                values.get("Environment") == "verification",
                "Not a verification resource",
            ),
            (values.get("RecoveryRun") == manifest["run"], "Different rehearsal run"),
            (values.get("SourceDB") == manifest["source"], "Source tag mismatch"),
        ]
    )
    for allowed, message in checks:
        if not allowed:
            raise ValueError(message)


def backup_window_in_business_hours(window):
    """UTC RDS daily window must fit wholly inside 08:30–19:00 Asia/Seoul."""
    match = re.fullmatch(r"([0-2][0-9]):([0-5][0-9])-([0-2][0-9]):([0-5][0-9])", window)
    if not match:
        return False
    sh, sm, eh, em = map(int, match.groups())
    if sh > 23 or eh > 23:
        return False
    start = (sh * 60 + sm + 540) % 1440
    end = (eh * 60 + em + 540) % 1440
    return 510 <= start < end <= 1140 and end - start >= 30


class Rehearsal:
    def __init__(self, workdir, profile="barofit", region="ap-northeast-2"):
        self.workdir = pathlib.Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.command = ["aws", "--profile", profile, "--region", region]

    def aws(self, *arguments):
        output = subprocess.check_output(self.command + list(arguments))
        return json.loads(output) if output.strip() else {}

    def save(self, name, value):
        (self.workdir / name).write_text(json.dumps(value, indent=2))

    def inventory(self, source):
        db = self.aws(
            "rds", "describe-db-instances", "--db-instance-identifier", source
        )["DBInstances"][0]
        assert db["DBInstanceStatus"] == "available", "Source must be available"
        assert (
            db["StorageEncrypted"] and not db["PubliclyAccessible"]
        ), "Expected private encrypted source"
        assert db["BackupRetentionPeriod"] > 0 and db.get(
            "LatestRestorableTime"
        ), "PITR is not available"
        self.save("source-inventory.json", db)
        return db

    def restore(self, source):
        assert not (
            self.workdir / "run.json"
        ).exists(), "Use the existing run or a new empty workdir"
        db = self.inventory(source)
        now = datetime.datetime.now(datetime.timezone.utc)
        run = now.strftime("%Y%m%d%H%M%S")
        target = "barofit-recovery-" + run
        tags = [
            {"Key": key, "Value": value}
            for key, value in {
                "Project": "barofit",
                "Environment": "verification",
                "ManagedBy": OWNER,
                "RecoveryRun": run,
                "SourceDB": source,
                "ExpiresAt": (now + datetime.timedelta(hours=4)).isoformat(),
            }.items()
        ]
        group = self.aws(
            "ec2",
            "create-security-group",
            "--group-name",
            target,
            "--description",
            "Temporary private RDS PITR rehearsal; verifier Pod IPs only",
            "--vpc-id",
            db["DBSubnetGroup"]["VpcId"],
            "--tag-specifications",
            json.dumps([{"ResourceType": "security-group", "Tags": tags}]),
        )["GroupId"]
        manifest = {
            "run": run,
            "source": source,
            "target": target,
            "securityGroup": group,
            "restorePoint": db["LatestRestorableTime"],
            "requestedAt": now.isoformat(),
            "sourceEndpointUnchanged": db["Endpoint"]["Address"],
            "sourceMasterUsername": db["MasterUsername"],
            "sourceDbName": db.get("DBName", "barofit"),
        }
        self.save("run.json", manifest)
        self.aws(
            "ec2",
            "revoke-security-group-egress",
            "--group-id",
            group,
            "--ip-permissions",
            json.dumps([{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]),
        )
        request = {
            "SourceDBInstanceIdentifier": source,
            "TargetDBInstanceIdentifier": target,
            "RestoreTime": db["LatestRestorableTime"],
            "DBInstanceClass": db["DBInstanceClass"],
            "DBSubnetGroupName": db["DBSubnetGroup"]["DBSubnetGroupName"],
            "DBParameterGroupName": db["DBParameterGroups"][0]["DBParameterGroupName"],
            "VpcSecurityGroupIds": [group],
            "Port": db["Endpoint"]["Port"],
            "PubliclyAccessible": False,
            "MultiAZ": False,
            "DeletionProtection": False,
            "CopyTagsToSnapshot": False,
            "Tags": tags,
        }
        self.save("restore-request.json", request)
        self.aws(
            "rds",
            "restore-db-instance-to-point-in-time",
            "--cli-input-json",
            "file://" + str((self.workdir / "restore-request.json").resolve()),
        )
        return {
            "target": target,
            "restorePoint": db["LatestRestorableTime"],
            "initialIngressRules": 0,
        }

    def status(self):
        manifest = json.loads((self.workdir / "run.json").read_text())
        db = self.aws(
            "rds",
            "describe-db-instances",
            "--db-instance-identifier",
            manifest["target"],
        )["DBInstances"][0]
        state = {
            "at": utc_now(),
            "target": db["DBInstanceIdentifier"],
            "status": db["DBInstanceStatus"],
            "encrypted": db["StorageEncrypted"],
            "public": db["PubliclyAccessible"],
            "endpoint": db.get("Endpoint", {}).get("Address"),
        }
        self.save("restore-status.json", state)
        return state

    def delete_restored_database(self):
        manifest = json.loads((self.workdir / "run.json").read_text())
        db = self.aws(
            "rds",
            "describe-db-instances",
            "--db-instance-identifier",
            manifest["target"],
        )["DBInstances"][0]
        tags = self.aws(
            "rds", "list-tags-for-resource", "--resource-name", db["DBInstanceArn"]
        )["TagList"]
        assert_disposable(manifest, db["DBInstanceIdentifier"], tags)
        assert not db["DeletionProtection"], "Never disable protection automatically"
        self.aws(
            "rds",
            "delete-db-instance",
            "--db-instance-identifier",
            manifest["target"],
            "--skip-final-snapshot",
            "--delete-automated-backups",
        )
        result = {
            "at": utc_now(),
            "target": manifest["target"],
            "deletionRequested": True,
            "sourceDatabaseUnchanged": True,
            "requiresSecurityGroupCleanupAfterDeletion": manifest["securityGroup"],
        }
        self.save("cleanup-request.json", result)
        return result

    def delete_security_group(self):
        manifest = json.loads((self.workdir / "run.json").read_text())
        databases = self.aws("rds", "describe-db-instances")["DBInstances"]
        assert all(
            db["DBInstanceIdentifier"] != manifest["target"] for db in databases
        ), "Delete the restored DB first"
        group = self.aws(
            "ec2", "describe-security-groups", "--group-ids", manifest["securityGroup"]
        )["SecurityGroups"][0]
        assert_disposable(manifest, group["GroupName"], group.get("Tags", []))
        self.aws("ec2", "delete-security-group", "--group-id", group["GroupId"])
        result = {
            "at": utc_now(),
            "deletedSecurityGroup": group["GroupId"],
            "sourceSecurityGroupUnchanged": True,
        }
        self.save("security-group-cleanup.json", result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--profile", default="barofit")
    parser.add_argument("--region", default="ap-northeast-2")
    parser.add_argument(
        "action",
        choices=["inventory", "restore", "status", "delete-restored", "delete-group"],
    )
    parser.add_argument("--source", default="barofit-prod-postgres")
    args = parser.parse_args()
    rehearsal = Rehearsal(args.workdir, args.profile, args.region)
    if args.action == "inventory":
        db = rehearsal.inventory(args.source)
        result = {
            "source": args.source,
            "backupRetentionDays": db["BackupRetentionPeriod"],
            "latestRestorable": db["LatestRestorableTime"],
        }
    elif args.action == "restore":
        result = rehearsal.restore(args.source)
    elif args.action == "status":
        result = rehearsal.status()
    elif args.action == "delete-restored":
        result = rehearsal.delete_restored_database()
    else:
        result = rehearsal.delete_security_group()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
