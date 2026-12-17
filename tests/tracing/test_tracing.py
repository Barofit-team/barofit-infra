import os,pathlib,subprocess,unittest,yaml
ROOT=pathlib.Path(__file__).resolve().parents[2]
HELM=os.environ.get('HELM','helm')
def render(chart,args=()):
 return [x for x in yaml.safe_load_all(subprocess.check_output([HELM,'template','barofit',str(ROOT/chart),'-n','barofit',*args],text=True))if x]
class TracingTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  subprocess.run([HELM,'dependency','build',str(ROOT/'infra/umbrella')],check=True,stdout=subprocess.DEVNULL)
  cls.prod=render('infra/umbrella',['-f',str(ROOT/'infra/values-ecr-prod.yaml')]);cls.off=render('infra/umbrella',['-f',str(ROOT/'infra/values-ecr-prod.yaml'),'--set','global.tracing.enabled=false']);cls.platform=render('infra/tracing')
 def test_java_stable_connects_same_receiver_and_preserves_jvm(self):
  for x in self.prod:
   if x['kind']!='Deployment' or x['metadata']['name'] not in ['identity-service','routine-service','workout-service','analytics-service','report-service']:continue
   p=x['spec']['template']['spec'];c=p['containers'][0];env={i['name']:i.get('value')for i in c['env']};self.assertIn('-javaagent:/otel/agent.jar',env['JAVA_TOOL_OPTIONS']);self.assertIn('-XX:MaxRAMPercentage=33',env['JAVA_TOOL_OPTIONS']);self.assertEqual(env['OTEL_INSTRUMENTATION_JDBC_DATASOURCE_ENABLED'],'true');self.assertEqual(env['OTEL_INSTRUMENTATION_COMMON_DB_STATEMENT_SANITIZER_ENABLED'],'true');self.assertEqual(env['OTEL_INSTRUMENTATION_JDBC_EXPERIMENTAL_CAPTURE_QUERY_PARAMETERS'],'false');self.assertEqual(env['OTEL_METRICS_EXPORTER'],'none');self.assertEqual(env['OTEL_LOGS_EXPORTER'],'none');self.assertIn('@sha256:',p['initContainers'][0]['image']);self.assertTrue(next(v for v in c['volumeMounts']if v['name']=='otel-agent')['readOnly'])
 def test_disabled_rolls_back_agent_and_gateway(self):
  for x in self.off:
   if x['kind']!='Deployment':continue
   p=x['spec']['template']['spec'];self.assertFalse(any(i['name']=='otel-agent'for i in p.get('initContainers',[])))
   if x['metadata']['name']=='gateway':self.assertNotIn('-otel',p['containers'][0]['image'])
 def test_gateway_loads_module_without_maintenance(self):
  docs=render('infra/umbrella',['-f',str(ROOT/'infra/values-ecr-prod.yaml'),'--set','gateway.maintenance.enabled=false'])
  gateway=next(x for x in docs if x['kind']=='Deployment'and x['metadata']['name']=='gateway')
  self.assertIn('load_module /etc/nginx/modules/ngx_otel_module.so;',gateway['spec']['template']['spec']['containers'][0]['args'][-1])
 def test_missing_agent_is_rejected_before_deploy(self):
  result=subprocess.run([HELM,'template','barofit',str(ROOT/'infra/umbrella'),'-f',str(ROOT/'infra/values-ecr-prod.yaml'),'--set','global.tracing.agentImage='],capture_output=True,text=True)
  self.assertNotEqual(result.returncode,0);self.assertIn('global.tracing.agentImage is required',result.stderr)
 def test_canary_never_references_missing_agent(self):
  for x in self.prod:
   if x['kind']=='Deployment'and x['metadata']['name'].endswith('-canary'):
    self.assertNotIn('-javaagent',str(x['spec']['template']['spec']))
 def test_gateway_has_root_span_and_w3c_context(self):
  c=next(x for x in self.prod if x['kind']=='ConfigMap'and x['metadata']['name']=='gateway-nginx-conf')['data']['default.conf'];self.assertIn('otel_trace_context propagate;',c);self.assertIn('otel_trace on;',c);self.assertIn('$otel_trace_id',c);self.assertIn('"upstream_status"',c);self.assertNotIn('$http_authorization',c)
 def test_no_tracing_public_ingress_and_bounded_storage(self):
  self.assertFalse(any(x['kind']=='Ingress'for x in self.platform));self.assertTrue(all(x['spec']['type']=='ClusterIP'for x in self.platform if x['kind']=='Service'));pvc=next(x for x in self.platform if x['kind']=='PersistentVolumeClaim');self.assertEqual(pvc['spec']['resources']['requests']['storage'],'5Gi');self.assertEqual(pvc['metadata']['annotations']['helm.sh/resource-policy'],'keep')
 def test_errors_and_slow_retained_normal_sampled(self):
  d=next(x for x in self.platform if x['kind']=='ConfigMap'and x['metadata']['name']=='barofit-tracing')['data'];s=d['config.alloy'];self.assertIn('status_codes = ["ERROR"]',s);self.assertIn('threshold_ms = 500',s);self.assertIn('sampling_percentage = 10',s);self.assertIn('num_traces = 5000',s);self.assertIn('memory_limiter',s);self.assertIn('delete_key(attributes, "url.query")',s);self.assertIn('block_retention: 72h',d['tempo.yaml'])
 def test_loki_link_never_adds_trace_id_label(self):
  v=yaml.safe_load((ROOT/'infra/monitoring/values.yaml').read_text());l=v['kube-prometheus-stack']['grafana']['additionalDataSources'][0];self.assertEqual(l['jsonData']['derivedFields'][0]['datasourceUid'],'tempo');self.assertNotIn('target_label = "trace_id"',v['alloy']['alloy']['configMap']['content'])
if __name__=='__main__':unittest.main()
