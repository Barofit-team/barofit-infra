"""Forward Karpenter Spot interruption and rebalance EventBridge events to Discord."""
import json
import os
from datetime import datetime, timezone
from urllib import request as urllib_request
from zoneinfo import ZoneInfo

import boto3
from botocore.exceptions import ClientError

KST = ZoneInfo('Asia/Seoul')
EVENT_STYLES = {
    'EC2 Spot Instance Interruption Warning': {
        'title': '🚨 [BaroFit Prod] Spot 인스턴스 회수 경고 (2분 전)',
        'color': 0xE74C3C,
        'summary': '2분 내 강제 종료 예정 — Karpenter가 대체 노드 프로비저닝 및 Drain을 진행합니다.',
    },
    'EC2 Instance Rebalance Recommendation': {
        'title': '⚠️ [BaroFit Prod] Spot 인스턴스 Rebalance 권고',
        'color': 0xF39C12,
        'summary': 'Spot 풀 회수 위험이 상승했습니다 — Karpenter가 선제적 교체를 검토합니다.',
    },
}

_cached_webhook = None


def _get_webhook_url(secrets_client):
    global _cached_webhook
    if _cached_webhook:
        return _cached_webhook
    secret_id = os.environ.get('DISCORD_SECRET_ID', 'barofit/prod/monitoring-discord')
    raw = secrets_client.get_secret_value(SecretId=secret_id)['SecretString']
    url = json.loads(raw)['webhook-url']
    _cached_webhook = url
    return url


def _describe_instance_metadata(ec2_client, instance_id):
    try:
        res = ec2_client.describe_instances(InstanceIds=[instance_id])
        inst = res['Reservations'][0]['Instances'][0]
    except (ClientError, IndexError, KeyError):
        return None
    tags = {t['Key']: t['Value'] for t in inst.get('Tags', [])}
    return {
        'instanceType': inst.get('InstanceType', 'unknown'),
        'az': inst.get('Placement', {}).get('AvailabilityZone', 'unknown'),
        'cluster': tags.get('eks:eks-cluster-name', ''),
        'nodepool': tags.get('karpenter.sh/nodepool', ''),
    }


def _format_kst(iso_time):
    if not iso_time:
        return datetime.now(KST).strftime('%Y-%m-%d %H:%M:%S KST')
    dt = datetime.fromisoformat(iso_time.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).strftime('%Y-%m-%d %H:%M:%S KST')


def _post_discord(webhook_url, payload):
    body = json.dumps(payload).encode('utf-8')
    req = urllib_request.Request(
        webhook_url,
        data=body,
        headers={
            'Content-Type': 'application/json',
            'User-Agent': 'barofit-karpenter-spot-alert/1.0',
        },
        method='POST',
    )
    with urllib_request.urlopen(req, timeout=10) as resp:
        return resp.status


def handler(event, context):
    detail_type = event.get('detail-type', '')
    style = EVENT_STYLES.get(detail_type)
    if not style:
        return {'result': 'ignored_event_type', 'detailType': detail_type}

    detail = event.get('detail') or {}
    instance_id = detail.get('instance-id')
    if not instance_id:
        raise ValueError('Missing detail.instance-id in EventBridge event')

    cluster_name = os.environ.get('CLUSTER_NAME', 'barofit-prod')
    ec2 = boto3.client('ec2')
    meta = _describe_instance_metadata(ec2, instance_id)
    if meta is not None:
        if meta['cluster'] != cluster_name or not meta['nodepool']:
            return {'result': 'ignored_non_karpenter_instance', 'instanceId': instance_id}

    instance_type = meta['instanceType'] if meta else 'unknown'
    az = meta['az'] if meta else 'unknown'
    nodepool = meta['nodepool'] if meta else 'unknown'
    action = detail.get('instance-action', '-')
    occurred_kst = _format_kst(event.get('time'))

    fields = [
        {'name': '클러스터', 'value': f'`{cluster_name}`', 'inline': True},
        {'name': 'NodePool', 'value': f'`{nodepool}`', 'inline': True},
        {'name': '인스턴스 ID', 'value': f'`{instance_id}`', 'inline': True},
        {'name': '인스턴스 타입', 'value': f'`{instance_type}`', 'inline': True},
        {'name': '가용 영역 (AZ)', 'value': f'`{az}`', 'inline': True},
        {'name': '조치 / 시각', 'value': f'`{action}` · {occurred_kst}', 'inline': True},
    ]
    payload = {
        'embeds': [
            {
                'title': style['title'],
                'description': style['summary'],
                'color': style['color'],
                'fields': fields,
            }
        ]
    }

    secrets = boto3.client('secretsmanager')
    webhook_url = _get_webhook_url(secrets)
    status = _post_discord(webhook_url, payload)
    result = {'result': 'sent', 'status': status, 'detailType': detail_type, 'instanceId': instance_id}
    print(json.dumps(result))
    return result
