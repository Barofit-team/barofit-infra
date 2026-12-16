#!/usr/bin/env python3
"""Extract real rendered workloads and namespace fixtures for offline policy evaluation."""
import argparse,pathlib,yaml
KINDS={'Pod','Deployment','StatefulSet','DaemonSet','Job','CronJob'}
def extract(documents,namespace='barofit'):
 result=[{'apiVersion':'v1','kind':'Namespace','metadata':{'name':namespace,'labels':{'kubernetes.io/metadata.name':namespace}}}]
 for item in documents:
  if not item or item.get('kind')not in KINDS:continue
  item.setdefault('metadata',{}).setdefault('namespace',namespace);result.append(item)
 if len(result)==1:raise ValueError('No workloads found; refusing an empty policy check')
 return result
if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',type=pathlib.Path,required=True);p.add_argument('--output',type=pathlib.Path,required=True);a=p.parse_args();rows=extract(yaml.safe_load_all(a.input.read_text()));a.output.write_text(yaml.safe_dump_all(rows,sort_keys=False));print(f'Extracted{len(rows)-1}workloads; namespace fixture included')
