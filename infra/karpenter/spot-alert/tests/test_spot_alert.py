import importlib.util
import json
import os
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]


class _FakeClientError(Exception):
    pass


class SpotAlertTest(unittest.TestCase):
    def setUp(self):
        self.ec2, self.secrets = MagicMock(), MagicMock()
        boto = ModuleType('boto3')
        boto.client = MagicMock(side_effect=lambda name: {'ec2': self.ec2, 'secretsmanager': self.secrets}[name])
        botocore_exc = ModuleType('botocore.exceptions')
        botocore_exc.ClientError = _FakeClientError
        botocore = ModuleType('botocore')
        botocore.exceptions = botocore_exc

        self.env = patch.dict(os.environ, {
            'CLUSTER_NAME': 'barofit-prod',
            'DISCORD_SECRET_ID': 'barofit/prod/monitoring-discord',
        })
        self.env.start()
        self.addCleanup(self.env.stop)

        with patch.dict('sys.modules', {
            'boto3': boto,
            'botocore': botocore,
            'botocore.exceptions': botocore_exc,
        }):
            spec = importlib.util.spec_from_file_location('spot_alert_handler', ROOT / 'handler.py')
            self.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.module)

        self.module._cached_webhook = None
        self.secrets.get_secret_value.return_value = {
            'SecretString': json.dumps({'webhook-url': 'https://discord.com/api/webhooks/123/abc'})
        }
        self.ec2.describe_instances.return_value = {
            'Reservations': [{
                'Instances': [{
                    'InstanceType': 't3.xlarge',
                    'Placement': {'AvailabilityZone': 'ap-northeast-2a'},
                    'Tags': [
                        {'Key': 'eks:eks-cluster-name', 'Value': 'barofit-prod'},
                        {'Key': 'karpenter.sh/nodepool', 'Value': 'default'},
                    ],
                }]
            }]
        }
        self.sent_requests = []
        resp_mock = MagicMock()
        resp_mock.status = 204
        resp_mock.__enter__.return_value = resp_mock

        def fake_urlopen(req, timeout=10):
            self.sent_requests.append((req.full_url, dict(req.header_items()), json.loads(req.data.decode())))
            return resp_mock

        url_patch = patch.object(self.module.urllib_request, 'urlopen', side_effect=fake_urlopen)
        url_patch.start()
        self.addCleanup(url_patch.stop)

    def test_sends_red_embed_for_spot_interruption_warning(self):
        event = {
            'detail-type': 'EC2 Spot Instance Interruption Warning',
            'time': '2026-12-17T01:00:00Z',
            'detail': {'instance-id': 'i-spot123', 'instance-action': 'terminate'},
        }
        result = self.module.handler(event, None)
        self.assertEqual(result['result'], 'sent')
        self.assertEqual(len(self.sent_requests), 1)
        url, headers, payload = self.sent_requests[0]
        self.assertEqual(url, 'https://discord.com/api/webhooks/123/abc')
        self.assertIn('User-agent', headers)
        embed = payload['embeds'][0]
        self.assertEqual(embed['color'], 0xE74C3C)
        self.assertIn('회수 경고', embed['title'])
        values = {f['name']: f['value'] for f in embed['fields']}
        self.assertEqual(values['인스턴스 ID'], '`i-spot123`')
        self.assertEqual(values['인스턴스 타입'], '`t3.xlarge`')
        self.assertIn('2026-12-17 10:00:00 KST', values['조치 / 시각'])

    def test_sends_amber_embed_for_rebalance_recommendation(self):
        event = {
            'detail-type': 'EC2 Instance Rebalance Recommendation',
            'time': '2026-12-17T01:05:00Z',
            'detail': {'instance-id': 'i-rebal456'},
        }
        result = self.module.handler(event, None)
        self.assertEqual(result['result'], 'sent')
        embed = self.sent_requests[0][2]['embeds'][0]
        self.assertEqual(embed['color'], 0xF39C12)
        self.assertIn('Rebalance', embed['title'])

    def test_ignores_non_karpenter_or_other_cluster_instances(self):
        self.ec2.describe_instances.return_value = {
            'Reservations': [{
                'Instances': [{
                    'InstanceType': 't3.medium',
                    'Placement': {'AvailabilityZone': 'ap-northeast-2a'},
                    'Tags': [{'Key': 'Name', 'Value': 'unrelated-ec2'}],
                }]
            }]
        }
        event = {
            'detail-type': 'EC2 Spot Instance Interruption Warning',
            'detail': {'instance-id': 'i-other'},
        }
        result = self.module.handler(event, None)
        self.assertEqual(result['result'], 'ignored_non_karpenter_instance')
        self.assertEqual(len(self.sent_requests), 0)

    def test_still_sends_alert_if_describe_instances_fails(self):
        self.ec2.describe_instances.side_effect = _FakeClientError('InvalidInstanceID.NotFound')
        event = {
            'detail-type': 'EC2 Spot Instance Interruption Warning',
            'detail': {'instance-id': 'i-gone'},
        }
        result = self.module.handler(event, None)
        self.assertEqual(result['result'], 'sent')
        values = {f['name']: f['value'] for f in self.sent_requests[0][2]['embeds'][0]['fields']}
        self.assertEqual(values['인스턴스 타입'], '`unknown`')

    def test_ignores_unknown_event_type(self):
        result = self.module.handler({'detail-type': 'Other Event', 'detail': {}}, None)
        self.assertEqual(result['result'], 'ignored_event_type')
        self.assertEqual(len(self.sent_requests), 0)


if __name__ == '__main__':
    unittest.main()
