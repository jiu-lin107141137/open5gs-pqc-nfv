#!/usr/bin/env python3
"""Sequential mesh stress stages with prefill, metadata reports and no retries."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from load_docker_mesh import workload
from mesh_inventory import Inventory


def stages(counts, concurrency):
    if (len(counts)!=len(concurrency) or not 1<=len(counts)<=8
        or any(not 1<=n<=10000 for n in counts)
        or any(not 1<=n<=16 for n in concurrency)):
        raise ValueError('provide 1–8 matching request/concurrency stages within supported limits')
    return list(zip(counts,concurrency))


def save(path,report):
    temp=path.with_suffix('.tmp')
    with temp.open('w') as stream:
        json.dump(report,stream,indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp,path)


def run(compose,output,selected,prefill_blocks=128,prefill_timeout=900,execute=workload):
    config=json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    if json.loads(compose.read_text())['name']!='qkdn-mesh8':raise ValueError('requires qkdn-mesh8')
    output.mkdir(mode=0o700,parents=True,exist_ok=False)
    report={'status':'running','started_utc':datetime.now(timezone.utc).isoformat(),
            'stages':[], 'notes':['256-bit application keys; zero submission interval.',
            'Prefill establishes a minimum floor, not identical starting inventory.',
            'Stages continue after reported allocation failures; no failed request is retried.',
            'A stage failure rate is a workload result, not proof of key corruption.',
            'No topology, generation settings, credentials or state volumes are changed.']}
    save(output/'summary.json',report)
    try:
        for index,(requests,concurrency) in enumerate(selected,1):
            filename=f'stage-{index}-n{requests}-c{concurrency}.json'
            item={'requests':requests,'concurrency':concurrency,'report':filename,'status':'running'}
            report['stages'].append(item)
            save(output/'summary.json',report)
            print(f'[{index}/{len(selected)}] {requests} allocations; concurrency {concurrency}; interval 0',flush=True)
            result=execute(compose,requests,concurrency,0,
                inventory=Inventory(compose,config,60),prefill_blocks=prefill_blocks,prefill_timeout=prefill_timeout)
            save(output/filename,result)
            item.update(status=result['status'],matched=result.get('matched_deliveries',0),
                        failed_or_uncertain=result.get('failed_or_uncertain',0),
                        deliveries_per_second=result.get('matched_deliveries_per_second'),
                        allocation_latency=result.get('allocation_key_latency'),
                        failure_reasons=result.get('failure_reasons',{}))
            save(output/'summary.json',report)
            if result['status']!='completed':
                report['status']='stopped_before_requests'
                break
        else:
            report['status']='completed_with_failures' if any(s['failed_or_uncertain'] for s in report['stages']) else 'passed'
    except KeyboardInterrupt:
        report['status']='interrupted'
        if report['stages'] and report['stages'][-1]['status']=='running':report['stages'][-1]['status']='interrupted'
    except Exception:
        # Do not persist exception strings from potentially key-bearing clients.
        report['status']='execution_error'
        if report['stages'] and report['stages'][-1]['status']=='running':report['stages'][-1]['status']='execution_error'
    finally:
        report['finished_utc']=datetime.now(timezone.utc).isoformat()
        save(output/'summary.json',report)
    return report


def main():
    root=Path(__file__).resolve().parents[1]
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose',type=Path,default=root/'dist/qkdn-mesh8/compose.json')
    parser.add_argument('--requests',type=int,nargs='+',default=[500,1000,2000])
    parser.add_argument('--concurrency',type=int,nargs='+',default=[4,8,16])
    parser.add_argument('--prefill-blocks',type=int,default=128)
    parser.add_argument('--prefill-timeout',type=int,default=900)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    try:selected=stages(args.requests,args.concurrency)
    except ValueError as error:parser.error(str(error))
    if not 2<=args.prefill_blocks<=8192 or not 0<=args.prefill_timeout<=3600:parser.error('invalid prefill limits')
    os.umask(0o077)
    try:
        # Cooperate with the regression runner; never race its node-stop scenarios.
        with (root/'dist/.regression.lock').open('a') as lease:
            fcntl.flock(lease.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            report=run(args.compose.resolve(),args.output.resolve(),selected,args.prefill_blocks,args.prefill_timeout)
        print('Stress status: '+report['status'])
        print('Summary: '+str(args.output.resolve()/'summary.json'))
        return 0 if report['status']=='passed' else 1
    except (OSError,ValueError,KeyError):
        print('Stress preflight failed: check mesh deployment, unused output directory and regression lock.',file=sys.stderr)
        return 1


if __name__=='__main__':sys.exit(main())
