#!/usr/bin/env python3
"""Deploy/clean up a labelled, internal-only diagnostic fixture with an ephemeral DB."""
import argparse,json,re,secrets,subprocess
p=argparse.ArgumentParser();p.add_argument('--kubeconfig',required=True);p.add_argument('--image');p.add_argument('--cleanup',action='store_true');a=p.parse_args();k=['kubectl','--kubeconfig',a.kubeconfig,'-n','monitoring'];label={'barofit.cloud/tracing-verification':'true'}
if a.cleanup:
 subprocess.run(k+['delete','deployment,service,configmap,secret','-l','barofit.cloud/tracing-verification=true','--ignore-not-found','--wait=true','--timeout=120s'],check=True);raise SystemExit()
if not a.image or not re.fullmatch(r'373514675861\.dkr\.ecr\.ap-northeast-2\.amazonaws\.com/barofit-tracing-verification:[\w.-]+@sha256:[a-f0-9]{64}',a.image):raise SystemExit('Pinned verification ECR image required')
password=secrets.token_urlsafe(32)
def meta(name):return {'name':name,'labels':label}
def secret_env(name):return {'name':name,'valueFrom':{'secretKeyRef':{'name':'tracing-verification-db','key':'password'}}}
def env(n,v):return {'name':n,'value':v}
def deploy(name,container,volumes=None):
 c=dict(container);c['securityContext']={'allowPrivilegeEscalation':False,'capabilities':{'drop':['NET_RAW']}};c['resources']={'requests':{'cpu':'50m','memory':'128Mi'},'limits':{'cpu':'500m','memory':'384Mi'}}
 if name=='tracing-verification-java':c['resources']['requests']['memory']='192Mi';c['resources']['limits']['memory']='512Mi'
 return {'apiVersion':'apps/v1','kind':'Deployment','metadata':meta(name),'spec':{'replicas':1,'selector':{'matchLabels':{'app':name}},'template':{'metadata':{'labels':{'app':name,'app.kubernetes.io/name':name,**label},'annotations':{'sidecar.istio.io/inject':'false'}},'spec':{'nodeSelector':{'node-role':'workload'},'automountServiceAccountToken':False,'containers':[c],'volumes':volumes or []}}}}
def service(name,port):return {'apiVersion':'v1','kind':'Service','metadata':meta(name),'spec':{'type':'ClusterIP','selector':{'app':name},'ports':[{'port':port,'targetPort':port}]}}
nginx='''load_module /etc/nginx/modules/ngx_otel_module.so;
events { worker_connections 128; }
http {
  otel_exporter { endpoint barofit-collector.monitoring.svc.cluster.local:4317; interval 1s; }
  otel_service_name tracing-verification-gateway;
  log_format traced escape=json '{"trace_id":"$otel_trace_id","span_id":"$otel_span_id","service_name":"tracing-verification-gateway","status":$status,"upstream_status":"$upstream_status","request_time":$request_time}';
  access_log /dev/stdout traced;
  server {
    listen 8080;
    otel_trace on;
    otel_trace_context propagate;
    add_header X-Trace-Id $otel_trace_id always;
    location / { proxy_pass http://tracing-verification-java:8080; }
  }
}
'''
items=[{'apiVersion':'v1','kind':'Secret','metadata':meta('tracing-verification-db'),'stringData':{'password':password}}, {'apiVersion':'v1','kind':'ConfigMap','metadata':meta('tracing-verification-gateway'),'data':{'nginx.conf':nginx}}]
items+=[deploy('tracing-verification-db',{'name':'postgres','image':'postgres:17.7-alpine','env':[env('POSTGRES_DB','verification'),env('POSTGRES_USER','verifier'),secret_env('POSTGRES_PASSWORD')],'readinessProbe':{'exec':{'command':['pg_isready','-U','verifier','-d','verification']},'periodSeconds':5},'volumeMounts':[{'name':'db','mountPath':'/var/lib/postgresql/data'}]},[{'name':'db','emptyDir':{'sizeLimit':'256Mi'}}]),service('tracing-verification-db',5432)]
items+=[deploy('tracing-verification-java',{'name':'java','image':a.image,'env':[env('DB_URL','jdbc:postgresql://tracing-verification-db:5432/verification'),env('DB_USERNAME','verifier'),secret_env('DB_PASSWORD'),env('OTEL_SERVICE_NAME','tracing-verification-java'),env('OTEL_EXPORTER_OTLP_ENDPOINT','http://barofit-collector:4318'),env('OTEL_EXPORTER_OTLP_PROTOCOL','http/protobuf'),env('OTEL_INSTRUMENTATION_JDBC_DATASOURCE_ENABLED','true'),env('OTEL_METRICS_EXPORTER','none'),env('OTEL_LOGS_EXPORTER','none')],'readinessProbe':{'httpGet':{'path':'/health','port':8080},'periodSeconds':5,'timeoutSeconds':2}}),service('tracing-verification-java',8080)]
items+=[deploy('tracing-verification-gateway',{'name':'nginx','image':'nginx:1.30.8-otel@sha256:3e627bc140c84c4b0a03d1f3495bc372c072e3f26bde311d22a0db48d18efed6','volumeMounts':[{'name':'nginx','mountPath':'/etc/nginx/nginx.conf','subPath':'nginx.conf','readOnly':True}]},[{'name':'nginx','configMap':{'name':'tracing-verification-gateway'}}]),service('tracing-verification-gateway',8080)]
subprocess.run(k+['apply','-f','-'],input=json.dumps({'apiVersion':'v1','kind':'List','items':items}),text=True,check=True)
print('Isolated fixtures created. No production DB or external AI is used. Clean up with --cleanup.')
