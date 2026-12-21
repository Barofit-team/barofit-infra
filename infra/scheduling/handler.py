"""Start/stop Barofit EKS, Karpenter, and RDS in Asia/Seoul business hours."""
import json, os, time
from datetime import datetime
from zoneinfo import ZoneInfo
import boto3


def _wait(fn, ok, timeout, lbl):
    end, st = time.monotonic() + timeout, None
    while time.monotonic() < end:
        st = fn()
        if st == ok: return st
        time.sleep(10)
    raise RuntimeError(f'{lbl} timeout ({st})')


def _ec2_ids(ec2, flt):
    return [i['InstanceId'] for pg in ec2.get_paginator('describe_instances').paginate(Filters=flt)
            for r in pg.get('Reservations', []) for i in r.get('Instances', [])]


def _nodegroup(eks, act):
    e = os.environ
    c, g = e['CLUSTER_NAME'], e['NODEGROUP_NAME']
    n = eks.describe_nodegroup(clusterName=c, nodegroupName=g)['nodegroup']
    if act == 'status': return {'status': n['status'], 'scaling': n['scalingConfig']}
    s = n['scalingConfig']
    mn = max(s['minSize'], int(e['START_MIN_SIZE'])) if act == 'start' else 0
    ds = max(s['desiredSize'], int(e['START_DESIRED_SIZE']), mn) if act == 'start' else 0
    if ds > s['maxSize']: raise RuntimeError('Configured morning size exceeds node group maximum')
    if s['minSize'] == mn and s['desiredSize'] == ds: return {'result': 'unchanged', 'desired': ds}
    if n['status'] != 'ACTIVE': raise RuntimeError('Node group not ACTIVE')
    u = eks.update_nodegroup_config(clusterName=c, nodegroupName=g, scalingConfig={'minSize': mn, 'desiredSize': ds})
    return {'result': 'requested', 'desired': ds, 'updateId': u['update']['id']}


def _mng_ec2_count(ec2):
    e = os.environ
    return len(_ec2_ids(ec2, [
        {'Name': 'tag:eks:cluster-name', 'Values': [e['CLUSTER_NAME']]},
        {'Name': 'tag:eks:nodegroup-name', 'Values': [e['NODEGROUP_NAME']]},
        {'Name': 'instance-state-name', 'Values': ['pending', 'running', 'stopping']},
    ]))


def _karpenter(ec2, act):
    ids = _ec2_ids(ec2, [
        {'Name': 'tag:eks:eks-cluster-name', 'Values': [os.environ['CLUSTER_NAME']]},
        {'Name': 'tag-key', 'Values': ['karpenter.sh/nodepool']},
        {'Name': 'instance-state-name', 'Values': ['pending', 'running', 'stopping', 'stopped']},
    ])
    if act == 'status': return {'count': len(ids), 'instanceIds': ids}
    if not ids: return {'result': 'unchanged', 'terminated': []}
    ec2.terminate_instances(InstanceIds=ids)
    return {'result': 'requested', 'terminated': ids}


def _database(rds, act):
    db = os.environ['DB_INSTANCE_ID']
    st = rds.describe_db_instances(DBInstanceIdentifier=db)['DBInstances'][0]['DBInstanceStatus']
    if act == 'status': return {'status': st}
    if (act == 'start' and st in ('available', 'starting')) or (act == 'stop' and st in ('stopped', 'stopping')):
        return {'result': 'unchanged', 'status': st}
    if st != ('stopped' if act == 'start' else 'available'): raise RuntimeError('Database transitional state')
    (rds.start_db_instance if act == 'start' else rds.stop_db_instance)(DBInstanceIdentifier=db)
    return {'result': 'requested', 'action': act}


def handler(event, context):
    act = event.get('action')
    if act not in ('start', 'stop', 'status'): raise ValueError('Expected action=start, stop, or status')
    now = datetime.now(ZoneInfo('Asia/Seoul'))
    if act != 'status' and ((act == 'start') != (510 <= now.hour * 60 + now.minute < 1140)):
        res = {'action': act, 'result': 'skipped_outside_action_window', 'time': now.isoformat()}
        print(json.dumps(res))
        return res
    eks, rds, ec2 = boto3.client('eks'), boto3.client('rds'), boto3.client('ec2')
    res = {'action': act, 'time': now.isoformat()}
    if act == 'start':
        res['rds'] = _database(rds, act)
        _wait(lambda: _database(rds, 'status')['status'], 'available', 240, 'DB')
        res['eks'] = _nodegroup(eks, act)
    else:
        res['eks'] = _nodegroup(eks, act)
        if act == 'stop': _wait(lambda: _mng_ec2_count(ec2), 0, 840, 'MNG')
        res['karpenter'] = _karpenter(ec2, act)
        res['rds'] = _database(rds, act)
    print(json.dumps(res))
    return res
