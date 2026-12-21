import importlib.util
import json
import os
from datetime import datetime
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]


class BusinessHoursTest(unittest.TestCase):
    def setUp(self):
        self.eks, self.rds, self.ec2 = MagicMock(), MagicMock(), MagicMock()
        boto = ModuleType('boto3')
        boto.client = MagicMock(side_effect=lambda name: {'eks': self.eks, 'rds': self.rds, 'ec2': self.ec2}[name])
        self.environment = patch.dict(os.environ, {
            'CLUSTER_NAME': 'barofit-prod', 'NODEGROUP_NAME': 'barofit-prod-ng',
            'DB_INSTANCE_ID': 'barofit-prod-postgres', 'START_MIN_SIZE': '2',
            'START_DESIRED_SIZE': '2'})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        with patch.dict('sys.modules', {'boto3': boto}):
            spec = importlib.util.spec_from_file_location('schedule_handler', ROOT / 'handler.py')
            self.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.module)
        self.elapsed = 0
        fake_time = MagicMock()
        fake_time.monotonic.side_effect = lambda: self.elapsed
        fake_time.sleep.side_effect = self.advance
        time_patch = patch.object(self.module, 'time', fake_time)
        time_patch.start()
        self.addCleanup(time_patch.stop)
        self.eks.describe_nodegroup.return_value = {'nodegroup': {
            'status': 'ACTIVE', 'scalingConfig': {'minSize': 2, 'maxSize': 3, 'desiredSize': 2}}}
        self.eks.update_nodegroup_config.return_value = {'update': {'id': 'update-id'}}
        self.mng_sequence = [[]]
        self.karpenter_ids = []
        self._configure_ec2()
        self.database('available')

    def _configure_ec2(self):
        paginator = MagicMock()

        def paginate(Filters):
            names = {f['Name'] for f in Filters}
            if 'tag:eks:nodegroup-name' in names:
                ids = self.mng_sequence.pop(0) if len(self.mng_sequence) > 1 else self.mng_sequence[0]
            else:
                ids = self.karpenter_ids
            reservations = [{'Instances': [{'InstanceId': i} for i in ids]}] if ids else []
            return [{'Reservations': reservations}]

        paginator.paginate.side_effect = paginate
        self.ec2.get_paginator.return_value = paginator

    def advance(self, seconds):
        self.elapsed += seconds

    def database(self, *statuses):
        remaining = list(statuses)
        self.rds.describe_db_instances.side_effect = lambda **_: {'DBInstances': [{
            'DBInstanceStatus': remaining.pop(0) if len(remaining) > 1 else remaining[0]}]}

    def at(self, hour, minute, action):
        clock = MagicMock()
        clock.now.return_value = datetime(2026, 11, 21, hour, minute)
        with patch.object(self.module, 'datetime', clock):
            return self.module.handler({'action': action}, None)

    def test_schedules_and_packaged_code_match_source(self):
        t = json.loads((ROOT / 'business-hours.template.json').read_text())
        source = (ROOT / 'handler.py').read_text()
        self.assertLessEqual(len(source), 4096)
        self.assertEqual(t['Resources']['Function']['Properties']['Code']['ZipFile'], source)
        for key, cron in [('StartSchedule', 'cron(30 8 * * ? *)'),
                          ('StopSchedule', 'cron(0 19 * * ? *)')]:
            p = t['Resources'][key]['Properties']
            self.assertEqual(p['ScheduleExpression'], cron)
            self.assertEqual(p['ScheduleExpressionTimezone'], 'Asia/Seoul')
            self.assertEqual(p['FlexibleTimeWindow'], {'Mode': 'OFF'})
            self.assertEqual(p['State'], 'ENABLED')

    def test_template_starts_two_system_nodes_and_outlives_database_wait(self):
        t = json.loads((ROOT / 'business-hours.template.json').read_text())
        self.assertEqual(t['Parameters']['StartMinSize']['Default'], 2)
        self.assertEqual(t['Parameters']['StartDesiredSize']['Default'], 2)
        self.assertEqual(t['Resources']['Function']['Properties']['Timeout'], 900)
        self.assertEqual(t['Resources']['AsyncRetries']['Properties']['MaximumEventAgeInSeconds'], 1800)
        self.assertEqual(t['Resources']['StopSchedule']['Properties']['Target']['RetryPolicy']['MaximumEventAgeInSeconds'], 1800)

    def test_start_is_idempotent_for_already_running_resources(self):
        result = self.at(8, 30, 'start')
        self.assertEqual(result['eks']['result'], 'unchanged')
        self.eks.update_nodegroup_config.assert_not_called()
        self.rds.start_db_instance.assert_not_called()

    def test_start_restores_nodes_and_stopped_database(self):
        self.eks.describe_nodegroup.return_value['nodegroup']['scalingConfig'].update(minSize=0, desiredSize=0)
        self.database('stopped', 'starting', 'available')
        self.at(8, 30, 'start')
        self.rds.start_db_instance.assert_called_once_with(DBInstanceIdentifier='barofit-prod-postgres')
        self.assertEqual(self.eks.update_nodegroup_config.call_args.kwargs['scalingConfig'],
                         {'minSize': 2, 'desiredSize': 2})
        self.assertEqual(self.elapsed, 10)

    def test_database_wait_timeout_leaves_nodes_unchanged(self):
        self.eks.describe_nodegroup.return_value['nodegroup']['scalingConfig'].update(minSize=0, desiredSize=0)
        self.database('stopped', 'starting', 'configuring-enhanced-monitoring')
        with self.assertRaisesRegex(RuntimeError, 'configuring-enhanced-monitoring'):
            self.at(8, 30, 'start')
        self.assertEqual(self.elapsed, 240)
        self.eks.update_nodegroup_config.assert_not_called()

    def test_start_refuses_to_exceed_node_group_maximum(self):
        self.eks.describe_nodegroup.return_value['nodegroup']['scalingConfig'].update(
            minSize=0, maxSize=1, desiredSize=0)
        with self.assertRaisesRegex(RuntimeError, 'exceeds node group maximum'):
            self.at(8, 30, 'start')
        self.eks.update_nodegroup_config.assert_not_called()

    def test_stop_waits_for_mng_ec2_zero_then_terminates_karpenter_and_stops_db(self):
        self.mng_sequence = [['i-mng1', 'i-mng2'], ['i-mng1'], []]
        self.karpenter_ids = ['i-karpenter1', 'i-karpenter2']
        result = self.at(19, 0, 'stop')
        config = self.eks.update_nodegroup_config.call_args.kwargs['scalingConfig']
        self.assertEqual(config, {'minSize': 0, 'desiredSize': 0})
        self.assertEqual(self.elapsed, 20)
        self.ec2.terminate_instances.assert_called_once_with(InstanceIds=['i-karpenter1', 'i-karpenter2'])
        self.assertEqual(result['karpenter'], {'result': 'requested', 'terminated': ['i-karpenter1', 'i-karpenter2']})
        self.rds.stop_db_instance.assert_called_once_with(DBInstanceIdentifier='barofit-prod-postgres')

    def test_stop_retry_still_waits_for_draining_mng_ec2_before_terminating_karpenter(self):
        self.eks.describe_nodegroup.return_value['nodegroup']['scalingConfig'].update(minSize=0, desiredSize=0)
        self.mng_sequence = [['i-mng1'], []]
        self.karpenter_ids = ['i-karpenter1']
        result = self.at(19, 1, 'stop')
        self.assertEqual(result['eks']['result'], 'unchanged')
        self.assertEqual(self.elapsed, 10)
        self.ec2.terminate_instances.assert_called_once_with(InstanceIds=['i-karpenter1'])

    def test_stop_with_no_karpenter_nodes_skips_terminate(self):
        result = self.at(19, 0, 'stop')
        self.ec2.terminate_instances.assert_not_called()
        self.assertEqual(result['karpenter'], {'result': 'unchanged', 'terminated': []})
        self.rds.stop_db_instance.assert_called_once_with(DBInstanceIdentifier='barofit-prod-postgres')

    def test_stop_retry_while_mng_is_updating_still_waits_and_stops_karpenter_and_db(self):
        self.eks.describe_nodegroup.return_value['nodegroup']['status'] = 'UPDATING'
        self.eks.describe_nodegroup.return_value['nodegroup']['scalingConfig'].update(minSize=0, desiredSize=0)
        self.mng_sequence = [['i-mng1'], []]
        self.karpenter_ids = ['i-karpenter1']
        result = self.at(19, 15, 'stop')
        self.assertEqual(result['eks']['result'], 'unchanged')
        self.assertEqual(self.elapsed, 10)
        self.ec2.terminate_instances.assert_called_once_with(InstanceIds=['i-karpenter1'])
        self.rds.stop_db_instance.assert_called_once_with(DBInstanceIdentifier='barofit-prod-postgres')

    def test_mng_shutdown_timeout_does_not_terminate_karpenter_or_stop_db(self):
        self.mng_sequence = [['i-mng1']]
        self.karpenter_ids = ['i-karpenter1']
        with self.assertRaisesRegex(RuntimeError, 'MNG timeout'):
            self.at(19, 0, 'stop')
        self.assertEqual(self.elapsed, 840)
        self.ec2.terminate_instances.assert_not_called()
        self.rds.stop_db_instance.assert_not_called()

    def test_late_start_retry_cannot_reopen_at_night(self):
        result = self.at(19, 0, 'start')
        self.assertEqual(result['result'], 'skipped_outside_action_window')
        self.eks.describe_nodegroup.assert_not_called()

    def test_late_stop_retry_cannot_close_in_business_hours(self):
        result = self.at(8, 30, 'stop')
        self.assertEqual(result['result'], 'skipped_outside_action_window')
        self.rds.describe_db_instances.assert_not_called()

    def test_before_opening_start_is_skipped(self):
        self.assertEqual(self.at(8, 29, 'start')['result'], 'skipped_outside_action_window')

    def test_start_preserves_existing_capacity_above_minimum(self):
        scaling = self.eks.describe_nodegroup.return_value['nodegroup']['scalingConfig']
        scaling['desiredSize'] = 3
        self.at(9, 0, 'start')
        self.eks.update_nodegroup_config.assert_not_called()
        scaling['minSize'] = 0
        self.at(9, 0, 'start')
        self.assertEqual(self.eks.update_nodegroup_config.call_args.kwargs['scalingConfig'],
                         {'minSize': 2, 'desiredSize': 3})

    def test_failed_node_update_does_not_stop_database(self):
        self.eks.describe_nodegroup.return_value['nodegroup']['status'] = 'UPDATING'
        with self.assertRaises(RuntimeError):
            self.at(19, 0, 'stop')
        self.ec2.terminate_instances.assert_not_called()
        self.rds.stop_db_instance.assert_not_called()

    def test_transitional_database_retries_instead_of_invalid_request(self):
        self.database('starting')
        with self.assertRaises(RuntimeError):
            self.module._database(self.rds, 'stop')
        self.rds.stop_db_instance.assert_not_called()

    def test_status_only_reads_without_changing_resources(self):
        self.karpenter_ids = ['i-karpenter1']
        result = self.at(22, 0, 'status')
        self.assertEqual(result['karpenter'], {'count': 1, 'instanceIds': ['i-karpenter1']})
        self.eks.update_nodegroup_config.assert_not_called()
        self.ec2.terminate_instances.assert_not_called()
        self.rds.start_db_instance.assert_not_called()
        self.rds.stop_db_instance.assert_not_called()


if __name__ == '__main__':
    unittest.main()
