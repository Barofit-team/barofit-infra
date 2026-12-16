#!/usr/bin/env python3
"""Server-side dry-run only: demonstrate guardrails without ever starting unsafe Pods."""
import argparse,copy,json,pathlib,subprocess,time,datetime
import yaml
ROOT=pathlib.Path(__file__).resolve().parents[2]
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--kubeconfig',required=True);p.add_argument('--phase',choices=['before','audit','deny'],required=True);p.add_argument('--output',type=pathlib.Path,required=True);a=p.parse_args()
 docs=list(yaml.safe_load_all((ROOT/'infra/security/kyverno/tests/resources.yaml').read_text()));selected=[x for x in docs if x['kind']=='Pod'and x['metadata']['name']not in ['ephemeral-privileged','zero-memory','missing-requests']]
 rows=[];cmd=['kubectl','--kubeconfig',a.kubeconfig,'--request-timeout=15s']
 for original in selected:
  o=copy.deepcopy(original);o['metadata']['namespace']='barofit-security-verification';o['metadata']['name']='guardrail-'+o['metadata']['name']
  start=time.monotonic();r=subprocess.run(cmd+['create','--dry-run=server','-f','-','-o','name'],input=json.dumps(o),capture_output=True,text=True,timeout=25)
  rows.append({'case':original['metadata']['name'],'accepted':r.returncode==0,'exitCode':r.returncode,'durationMs':round((time.monotonic()-start)*1000,2),'stdout':r.stdout.strip(),'stderr':r.stderr.strip(),'dryRun':True})
  print(f"{original['metadata']['name']}: {'ACCEPTED'if r.returncode==0 else'REJECTED'}",flush=True)
 bad=[x for x in rows if x['case']!='valid'];expected=all(x['accepted']for x in rows)if a.phase in ['before','audit']else all(not x['accepted']and 'barofit-'in x['stderr']for x in bad)and next(x for x in rows if x['case']=='valid')['accepted']
 result={'phase':a.phase,'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'allServerSideDryRun':True,'createdUnsafePods':0,'negativeCases':len(bad),'negativeAccepted':sum(x['accepted']for x in bad),'negativeRejected':sum(not x['accepted']for x in bad),'positiveAccepted':next(x for x in rows if x['case']=='valid')['accepted'],'expectedOutcome':expected,'cases':rows,'excludedCases':{'ephemeral-privileged':'ephemeralContainers requires a subresource update; covered by CLI engine test','missing-requests':'Kubernetes defaults requests from limits before admission; CLI separately rejects missing source requests','zero-memory':'Fixture has request greater than zero limit; API validation rejects before Kyverno'}}
 a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(result,indent=2));print(json.dumps({k:v for k,v in result.items()if k not in ['cases','excludedCases']},indent=2))
 if not expected:raise SystemExit(1)
if __name__=='__main__':main()
