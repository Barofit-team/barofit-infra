#!/usr/bin/env python3
"""Fetch the pinned official Java agent into a build directory; never execute it here."""
import argparse,hashlib,pathlib,shutil,urllib.request
VERSION='2.34.0'
SHA256='da44154cea128257779c8a782b9651fd7c0c6aa177cd3810f9a867ac8509555d'
p=argparse.ArgumentParser();p.add_argument('directory',type=pathlib.Path);a=p.parse_args();a.directory.mkdir(parents=True,exist_ok=True)
target=a.directory/'opentelemetry-javaagent.jar';urllib.request.urlretrieve(f'https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/download/v{VERSION}/opentelemetry-javaagent.jar',target)
if hashlib.sha256(target.read_bytes()).hexdigest()!=SHA256:target.unlink();raise SystemExit('Agent checksum mismatch')
shutil.copyfile(pathlib.Path(__file__).with_name('Dockerfile.agent'),a.directory/'Dockerfile');print('Verified official Java agent; build context ready')
