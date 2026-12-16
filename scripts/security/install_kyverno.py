#!/usr/bin/env python3
"""Install the pinned official Kyverno CLI only after checking its committed SHA256."""
import argparse,hashlib,json,pathlib,platform,tarfile,urllib.request,io
ROOT=pathlib.Path(__file__).resolve().parents[2]
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--dest',type=pathlib.Path,required=True);a=p.parse_args();v=json.loads((ROOT/'infra/security/kyverno/versions.json').read_text())
 osname=platform.system().lower();arch={'aarch64':'arm64','arm64':'arm64','x86_64':'x86_64','amd64':'x86_64'}[platform.machine().lower()];key=osname+'_'+arch
 expected=v['cliSha256'][key];name=f"kyverno-cli_{v['kyvernoVersion']}_{key}.tar.gz";url=f"https://github.com/kyverno/kyverno/releases/download/{v['kyvernoVersion']}/{name}"
 with urllib.request.urlopen(url,timeout=90)as r:raw=r.read()
 if hashlib.sha256(raw).hexdigest()!=expected:raise RuntimeError('Kyverno CLI checksum mismatch')
 with tarfile.open(fileobj=io.BytesIO(raw))as tf:
  member=next(x for x in tf.getmembers()if x.isfile()and pathlib.PurePosixPath(x.name).name=='kyverno');data=tf.extractfile(member).read()
 a.dest.parent.mkdir(parents=True,exist_ok=True);a.dest.write_bytes(data);a.dest.chmod(0o755);print(f'Installed Kyverno {v["kyvernoVersion"]};SHA256 verified')
if __name__=='__main__':main()
