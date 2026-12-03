#!/usr/bin/env python3
"""Validate the actual Helm-generated Discord templates, including escaping."""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--helm', default='helm')
parser.add_argument('--amtool', default='amtool')
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
rendered = subprocess.check_output([
    args.helm, 'template', 'monitoring', str(root / 'infra/monitoring'), '-n', 'monitoring',
    '-f', str(root / 'infra/monitoring/values-eks.yaml'),
    '-f', str(root / 'infra/monitoring/values-discord.yaml'),
    '--show-only', 'charts/kube-prometheus-stack/templates/alertmanager/secret.yaml'], text=True)
config = base64.b64decode(re.search(r'alertmanager.yaml: "([A-Za-z0-9+/=]+)"', rendered).group(1))
with tempfile.TemporaryDirectory() as directory:
    path = Path(directory)
    (path / 'config.yaml').write_bytes(config)
    parsed = json.loads(subprocess.check_output([
        'ruby', '-ryaml', '-rjson', '-e', 'puts JSON.generate(YAML.load_file(ARGV[0]))',
        str(path / 'config.yaml')], text=True))
    discord = next(r for r in parsed['receivers'] if r['name'] == 'discord')['discord_configs'][0]
    (path / 'actual.tmpl').write_text('\n'.join(
        '{{ define "barofit.' + key + '" }}' + discord[key] + '{{ end }}'
        for key in ('title', 'message')))
    for state in ('firing', 'resolved'):
        fixture = {'status': state, 'commonLabels': {'alertname': 'BarofitHttpServerErrors', 'severity': 'critical'},
                   'alerts': [{'status': state, 'labels': {'application': 'workout-service'},
                               'annotations': {'summary': 'HTTP 오류율 초과', 'description': '오류 로그 확인', 'observed_value': '8.2%'},
                               'startsAt': '2026-12-01T00:40:00Z', 'endsAt': '2026-12-01T00:45:00Z'}]}
        (path / 'data.json').write_text(json.dumps(fixture))
        for key in ('title', 'message'):
            output = subprocess.check_output([
                args.amtool, 'template', 'render', '--template.glob=' + str(path / 'actual.tmpl'),
                '--template.text={{ template "barofit.' + key + '" . }}',
                '--template.data=' + str(path / 'data.json')], text=True)
            assert '{{' not in output and '}}' not in output and '<no value>' not in output, output
            if key == 'title':
                assert ('🚨 긴급' if state == 'firing' else '✅ 복구') in output
            else:
                assert 'workout-service' in output and '12/01 09:40:00' in output
    print('PASS: Helm-generated Discord firing/resolved messages render without template syntax')
