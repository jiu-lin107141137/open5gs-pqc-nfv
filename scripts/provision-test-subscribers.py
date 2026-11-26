#!/usr/bin/env python3
"""Provision missing test subscribers without updating existing records or SQN.

Legacy invocation: provision-test-subscribers.py OUTPUT_DIRECTORY 10|100.
Use --db-container qkd-perf-db for the isolated gate 1.2 deployment.
Empty databases are supported; all existing target records are validated before
any write. Authentication material is never included in diagnostics.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess

ZERO='0'*32
CONTAINER_RE=re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*',re.ASCII)

def db_container(value):
    if not CONTAINER_RE.fullmatch(value):raise argparse.ArgumentTypeError('Invalid Docker container name')
    return value

def target_imsis(count):
    if count not in (10,100):raise ValueError('Subscriber count must be 10 or 100')
    return [str(1011234567891+i).zfill(15) for i in range(count)]

def run(args):
    # Do not propagate subprocess diagnostics, which may contain auth arguments.
    try:return subprocess.check_output(args,text=True,stderr=subprocess.PIPE,timeout=30)
    except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as exc:
        raise RuntimeError('Subscriber database operation failed') from None

def records(container,imsis):
    query='JSON.stringify(db.subscribers.find({imsi:{$in:'+json.dumps(imsis)+'}}).toArray())'
    result=json.loads(run(['docker','exec',container,'mongosh','--quiet','open5gs','--eval',query]))
    if not isinstance(result,list):raise ValueError('Invalid subscription query response')
    return result

def validate(record):
    imsi=record.get('imsi')
    if not isinstance(imsi,str) or not re.fullmatch(r'\d{15}',imsi,re.ASCII):raise ValueError('Invalid existing subscriber IMSI')
    sec=record.get('security',{})
    if sec.get('k')!=ZERO or sec.get('opc')!=ZERO or sec.get('amf')!='8000':raise ValueError('Existing auth parameters mismatch: '+imsi)
    if sec.get('op') is not None:raise ValueError('Existing OP/OPc configuration mismatch: '+imsi)
    if not any(x.get('sst')==1 and x.get('sd')=='000001' and any(y.get('name')=='internet' for y in x.get('session',[])) for x in record.get('slice',[])):
        raise ValueError('Existing slice/DNN mismatch: '+imsi)

def validate_records(items,imsis):
    indexed={};targets=set(imsis)
    for record in items:
        validate(record);imsi=record['imsi']
        if imsi not in targets:raise ValueError('Unexpected subscriber returned by target query')
        if imsi in indexed:raise ValueError('Duplicate subscription: '+imsi)
        indexed[imsi]=record
    return indexed

def provision(out,count,container='db'):
    container=db_container(container);imsis=target_imsis(count)
    # Resolve/create the destination before database writes, including on empty DB.
    out=Path(out)
    if out.is_symlink():raise ValueError('Output directory must not be a symlink')
    out.mkdir(parents=True,exist_ok=True)
    for name in ('imsis.txt','subscription-summary.json'):
        if (out/name).is_symlink():raise ValueError('Output files must not be symlinks')
    existing=validate_records(records(container,imsis),imsis)
    for imsi in imsis:
        if imsi in existing:
            print('PRESERVED existing subscription (SQN unchanged):',imsi)
        else:
            run(['docker','exec',container,'bash','/tmp/open5gs-dbctl','add_ue_with_slice',imsi,ZERO,ZERO,'internet','1','000001'])
            print('ADDED subscription:',imsi)
    verified=validate_records(records(container,imsis),imsis)
    if set(verified)!=set(imsis):raise ValueError('Final subscription set mismatch')
    for imsi,record in existing.items():
        before=record.get('security',{});after=verified[imsi].get('security',{})
        if ('sqn' in before,before.get('sqn'))!=('sqn' in after,after.get('sqn')):
            raise ValueError('Existing subscriber SQN changed: '+imsi)
    (out/'imsis.txt').write_text('\n'.join(imsis)+'\n')
    summary={'imsis':imsis,'sst':1,'sd':'000001','dnn':'internet','auth_parameters_verified':True,'existing_records_not_updated':True}
    (out/'subscription-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(f'SUBSCRIPTIONS_VERIFIED: {count} unique IMSIs, matching test parameters')
    return summary

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output_directory',type=Path)
    parser.add_argument('count',type=int,choices=(10,100))
    parser.add_argument('--db-container',type=db_container,default='db')
    args=parser.parse_args(argv)
    provision(args.output_directory,args.count,args.db_container)
    return 0

if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,RuntimeError) as exc:raise SystemExit(str(exc))
