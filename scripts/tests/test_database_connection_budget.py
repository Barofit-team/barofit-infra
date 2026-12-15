import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
HELM = os.environ.get('HELM_BIN') or shutil.which('helm')

@unittest.skipUnless(HELM, 'Helm required for rendered budget integration checks')
class DatabaseConnectionBudgetTests(unittest.TestCase):
    def render(self, *overrides, prod=True):
        args = [HELM, 'template', 'barofit', 'infra/umbrella', '--namespace', 'barofit',
                '-f', 'infra/values-ecr-prod.yaml' if prod else 'infra/values-ecr-dev.yaml']
        for value in overrides:
            args.extend(['--set', value])
        return subprocess.run(args, cwd=ROOT, capture_output=True, text=True)

    def test_all_services_and_canaries_fit_exact_sixty_connection_cap(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('maxApplicationConnections: "60"', result.stdout)
        self.assertIn('reservedConnections: "19"', result.stdout)
        raw = re.search(r'^  breakdown.json: (.+)$', result.stdout, re.MULTILINE).group(1)
        rows = json.loads(json.loads(raw))
        self.assertEqual({x['service'] for x in rows},
                         {'identity', 'routine', 'workout', 'analytics', 'report', 'coach'})
        self.assertEqual(sum(x['stableConnections'] + x['canaryConnections'] for x in rows), 60)
        self.assertTrue(all(x['canaryConnections'] == (1 if x['service'] == 'coach' else 2) for x in rows))
        self.assertEqual(next(x for x in rows if x['service'] == 'workout')['stablePoolMax'], 4)
        self.assertEqual(next(x for x in rows if x['service'] == 'report')['stablePoolMax'], 4)

    def test_canary_env_really_overrides_the_shared_pool(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = result.stdout.split('\n---\n')
        for name in ['identity', 'routine', 'workout', 'analytics', 'report', 'coach']:
            document = next(x for x in docs if 'kind: Deployment' in x
                            and f'name: {name}-service-canary\n' in x)
            keys = ['DB_POOL_MIN_SIZE', 'DB_POOL_MAX_SIZE'] if name == 'coach' else [
                'SPRING_DATASOURCE_HIKARI_MINIMUMIDLE',
                'SPRING_DATASOURCE_HIKARI_MAXIMUMPOOLSIZE']
            for key in keys:
                expected = 2 if name != 'coach' and 'MAXIMUMPOOLSIZE' in key else 1
                self.assertRegex(document, rf'- name: {key}\s+value: "{expected}"')

    def test_hpa_increase_cannot_silently_exceed_rds_budget(self):
        result = self.render('identity.autoscaling.maxReplicas=3')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DB connection budget exceeded: apps=63 available=60', result.stderr)

    def test_canary_pool_increase_is_included_in_budget(self):
        result = self.render('report.canary.dbPool.maxSize=3')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DB connection budget exceeded: apps=61 available=60', result.stderr)

    def test_invalid_minimum_is_rejected_before_deploy(self):
        result = self.render('coach.canary.dbPool.minSize=2')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Invalid coach canary DB pool', result.stderr)

    def test_development_render_keeps_independent_defaults(self):
        result = self.render(prod=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('maxApplicationConnections:', result.stdout)

if __name__ == '__main__':
    unittest.main()
