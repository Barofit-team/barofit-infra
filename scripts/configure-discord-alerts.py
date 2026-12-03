#!/usr/bin/env python3
"""Store a Discord webhook without putting credentials in argv, files or Git."""
import argparse
import getpass
import json
import re
import shlex
import shutil
from pathlib import Path
import subprocess

SECRET_ID = 'barofit/prod/monitoring-discord'


def valid_webhook(value):
    return bool(re.fullmatch(r'https://discord\.com/api/webhooks/[0-9]+/[A-Za-z0-9_.-]+', value))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', default='barofit')
    parser.add_argument('--region', default='ap-northeast-2')
    parser.add_argument('--rotate', action='store_true', help='Explicitly replace an existing webhook')
    args = parser.parse_args()
    webhook = getpass.getpass('Discord webhook URL (hidden): ').strip()
    if not valid_webhook(webhook):
        parser.error('Expected an HTTPS discord.com webhook URL')
    operation = 'put-secret-value' if args.rotate else 'create-secret'
    payload = {'SecretString': json.dumps({'webhook-url': webhook})}
    payload['SecretId' if args.rotate else 'Name'] = SECRET_ID
    # AWS CLI v2's file loader does not reliably read /dev/stdin on macOS.
    # Use its bundled SDK so credentials remain in memory rather than temp files.
    aws = shutil.which('aws')
    if not aws:
        raise SystemExit('AWS CLI is required')
    header = Path(aws).resolve().open().readline().strip()
    if not header.startswith('#!') or 'python' not in header:
        raise SystemExit('Run using an AWS CLI installation with a Python SDK')
    sdk_python = shlex.split(header[2:])
    sdk_code = """
import json, sys
from awscli.botocore.session import Session
payload = json.load(sys.stdin)
try:
    client = Session(profile=sys.argv[1]).create_client('secretsmanager', region_name=sys.argv[2])
    getattr(client, sys.argv[3])(**payload)
except Exception:
    sys.exit(1)
"""
    result = subprocess.run(
        sdk_python + ['-c', sdk_code, args.profile, args.region, operation.replace('-', '_')],
        input=json.dumps(payload), text=True, capture_output=True, check=False)
    if result.returncode:
        raise SystemExit('Secret storage failed. Check AWS permissions or existing Secret. Nothing was printed. Use --rotate only to replace an existing webhook.')
    print('Stored: ' + SECRET_ID + '. No Discord message was sent.')


if __name__ == '__main__':
    main()
