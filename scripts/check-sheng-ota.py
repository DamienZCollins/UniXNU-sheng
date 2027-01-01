#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline sheng OTA validation. No compiler, product, network, privileged helper or device."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=ROOT/'scripts'
TESTS=(
    'sources','overlay','uefi-transport','rescue','geometry','store','journal','provision','bootstrap',
    'owner','transport','apps','client','desk','menu','export','helper','activate','transactions','roundtrip',
)


def inputs():
    # Authoritative lists only. Do not execute arbitrary matching files.
    files=[SCRIPTS/('check-sheng-ota-'+name+'.py') for name in TESTS]
    if set(files)!=set(SCRIPTS.glob('check-sheng-ota-*.py')):
        raise ValueError('OTA suite inventory changed')
    files.extend([SCRIPTS/name for name in ('check-sheng-ota.py','sheng_ota_overlay.py','sheng_ota_sources.py',
                 'sheng_ota_store.py','export-sheng-ota.py','maintenance-boot.py','build-gop-legacy-display-27.py',
                 'build-maintenance.sh','package.sh','check-sheng-release.py','maintenance-verify.sh')])
    for folder in (ROOT/'ota',ROOT/'tools/sheng-ota'):
        files.extend(p for p in folder.rglob('*') if p.is_file() and p.suffix not in ('.md','.pyc') and
                     not any(part.startswith('.') for part in p.relative_to(folder).parts))
    digest=hashlib.sha256()
    for path in sorted(files,key=lambda p:p.relative_to(ROOT).as_posix()):
        if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=2**20:
            raise ValueError('Invalid test input')
        raw=path.read_bytes().replace(b'\r\n',b'\n')
        if path.suffix=='.py':
            ast.parse(raw,filename=path.name)
        digest.update(path.relative_to(ROOT).as_posix().encode()+b'\0'+hashlib.sha256(raw).digest())
    return digest.hexdigest()


def test(name,opts):
    if name=='cache':
        args=[SCRIPTS/'sheng_ota_sources.py',opts.sources]
    else:
        args=[SCRIPTS/f'check-sheng-ota-{name}.py']
        if name in ('uefi-transport','rescue','overlay'):
            args+=['--uefi',opts.uefi]
        if name=='overlay':
            args+=['--core',opts.core,'--sources',opts.sources]
    command=[sys.executable,'-I','-B','-X','utf8','-W','error',*args]
    result=subprocess.run(command,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          timeout=240)
    output=result.stdout.decode('utf-8','replace')
    count=re.search(r'(?m)^Ran (\d+) tests? in ',output)
    skip=re.search(r'OK \(skipped=(\d+)\)',output)
    cases=int(count[1]) if count else 0
    skipped=int(skip[1]) if skip else 0
    ok=result.returncode==0 and (cases>0 or name in ('cache','uefi-transport','overlay','rescue'))
    if name=='uefi-transport':
        syntax='C grammar parsed' in output
        ok=ok and (syntax or not opts.require_parser)
    if not ok:
        print('Failed suite:',name,file=sys.stderr)
        print(output[-3600:],file=sys.stderr)
    record=dict(name=name,success=ok,tests=cases,skipped=skipped)
    if name=='uefi-transport':record['pycparser']=syntax
    return record


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    for option in ('core','uefi','sources'):
        parser.add_argument('--'+option,type=lambda p:Path(p).resolve(strict=True),required=True)
    parser.add_argument('--json',action='store_true',help='Redacted machine-readable summary on stdout')
    parser.add_argument('--strict-posix',action='store_true',help='Require POSIX and no skipped unittests')
    parser.add_argument('--require-parser',action='store_true',help='Require the optional C grammar check')
    opts=parser.parse_args()
    if opts.strict_posix and os.name!='posix':
        parser.error('Use a POSIX host for the complete filesystem and permission tests')
    digest=inputs()
    runs=[]
    for name in ('cache',*TESTS):
        row=test(name,opts)
        runs.append(row)
        if not opts.json:
            print('PASS' if row['success'] else 'FAIL',name,row['tests'],'tests,',row['skipped'],'skips',
                  ('(C grammar '+('parsed' if row['pycparser'] else 'skipped')+')' if 'pycparser' in row else ''),
                  flush=True)
    skipped=sum(item['skipped'] for item in runs)
    count=sum(item['tests'] for item in runs)
    final_digest=inputs()
    unchanged=digest==final_digest
    if not unchanged:
        print('OTA inputs changed during validation. Run all checks on a single revision.',file=sys.stderr)
    ok=unchanged and all(row['success'] for row in runs) and (not opts.strict_posix or not skipped)
    report=dict(schema=1,platform=sys.platform,python=list(sys.version_info[:3]),source_sha256=digest,
                source_unchanged=unchanged,final_sha256=final_digest,success=ok,checks=runs,tests=count,skipped=skipped,
                scope='Offline source contracts and synthetic fixtures only')
    if opts.json:
        print(json.dumps(report,sort_keys=True,indent=2))
    else:
        print('PASS' if ok else 'FAIL',len(runs),'groups,',count-skipped,'unittests executed,',skipped,'skipped')
        print('Checked OTA inputs SHA-256',digest)
        print(report['scope'])
    return 0 if ok else 1


if __name__=='__main__':
    raise SystemExit(main())
