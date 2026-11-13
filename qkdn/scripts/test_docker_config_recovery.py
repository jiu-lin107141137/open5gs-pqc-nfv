#!/usr/bin/env python3
"""Post-activation RPC failure, node restart and durable link reconciliation."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from test_docker_simulation import Runner, TestFailure


WRAPPER = r'''
import json, os
from pathlib import Path
from distributed_qkdn.node.control.links import EndpointControl
original = EndpointControl.command
marker = Path(os.environ['QKDN_CONFIG_MARKER'])
def interrupted(self, operation, proposal):
    result = original(self, operation, proposal)
    if self.session.link['id']=='AB' and operation=='activate' and not marker.exists():
        with marker.open('w') as stream:
            json.dump({'version':result['version'],'blocked':result['blocked']},stream)
            stream.flush(); os.fsync(stream.fileno())
        raise ValueError('test-only interruption after durable activation')
    return result
EndpointControl.command = interrupted
from distributed_qkdn.deployment.__main__ import main
main(['run','--bundle','/bundle'])
'''


def reports(output):
    return {r['target']:r['result'] for r in (json.loads(line) for line in output.splitlines() if line.strip())}


def agreed(status):
    record=status['controller']['desired_links']['AB']
    if record['pending'] or record['blocked'] or record['mode']!='running':
        raise TestFailure('AB agreement remains blocked or pending')
    if any(status[n]['link_control']['AB']!=record for n in 'AB'):
        raise TestFailure('AB endpoint agreements differ from controller')
    return record


def run(compose):
    if json.loads(compose.read_text())['name']!='qkdn-docker':
        raise TestFailure('configuration interruption check requires the main qkdn-docker test project')
    runner=Runner(compose,180)
    runner.wait_network()
    def admin(*args,checked=True):
        method=runner.checked if checked else runner.call
        return method('exec','-T','manager','bash','/bundle/admin.sh',*args)
    def status(): return reports(admin('status').stdout)
    def control(action,patch=None,checked=True):
        args=['control-link','--link-id','AB','--action',action]
        if patch is not None: args+=['--parameters',json.dumps(patch)]
        return admin(*args,checked=checked)
    original=agreed(status())
    saved=compose.parent/('config-check-original-'+uuid.uuid4().hex+'.json')
    with os.fdopen(os.open(saved,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'w') as stream:
        json.dump({'link':'AB','record':original},stream,indent=2)
        stream.flush(); os.fsync(stream.fileno())
    print('Saved original AB policy: '+str(saved),flush=True)
    container=None
    restore_node=False
    restore_policy=False
    marker='/state/config-interruption-'+uuid.uuid4().hex+'.json'
    def docker(*args):
        response=subprocess.run(['docker',*args],capture_output=True,text=True,timeout=60)
        if response.returncode: raise TestFailure('configuration fault container operation failed')
        return response.stdout
    try:
        restore_node=True
        runner.checked('stop','node-b')
        response=runner.checked('run','--rm','-d','--no-deps','--use-aliases',
            '-e','PYTHONPATH=/bundle/app','-e','OPENSSL_CONF=/bundle/openssl.cnf',
            '-e','QKDN_CONFIG_MARKER='+marker,'--entrypoint','/opt/python/bin/python3','node-b','-c',WRAPPER)
        candidate=response.stdout.strip()
        if not re.fullmatch(r'[0-9a-f]{12,64}',candidate): raise TestFailure('invalid configuration fault container ID')
        container=candidate
        deadline=time.monotonic()+60
        while True:
            try:
                docker('exec',container,'bash','/bundle/check.sh','--network')
                break
            except TestFailure:
                if time.monotonic()>=deadline: raise
                time.sleep(1)
        restore_policy=True
        patch={'loss_probability':.12 if original['parameters']['loss_probability']!=.12 else .08}
        result=control('configure',patch,checked=False)
        if result.returncode==0: raise TestFailure('interrupted activation unexpectedly completed')
        raw=docker('exec',container,'/opt/python/bin/python3','-c',
            'from pathlib import Path; print(Path('+repr(marker)+').read_text())')
        marked=json.loads(raw)
        current=status()
        pending=current['controller']['desired_links']['AB']
        if (not pending['pending'] or not pending['blocked'] or not marked['blocked']
                or marked['version']!=pending['pending']['version']):
            raise TestFailure('interrupted activation was not durably recorded')
        for node in 'AB':
            endpoint=current[node]['link_control']['AB']
            if not endpoint['blocked'] or endpoint['pending']!=pending['pending']:
                raise TestFailure('endpoint did not retain the pending agreement')
        print('PASS: interrupted activation retained a durable pending agreement at manager/A/B',flush=True)
        docker('rm','-f',container)
        container=None
        runner.checked('start','node-b')
        restore_node=False
        runner.wait_network()
        current=status()
        if (not current['B']['link_control']['AB']['blocked']
                or current['B']['link_control']['AB']['pending']!=pending['pending']):
            raise TestFailure('node restart lost the pending link gate')
        def round_counts():
            source="import sqlite3,sys; db=sqlite3.connect('file:/state/'+sys.argv[1]+'/km.sqlite3?mode=ro',uri=True); print(db.execute(\"SELECT COUNT(*) FROM rounds WHERE link='AB'\").fetchone()[0])"
            return [int(runner.checked('exec','-T','node-'+n.lower(),'/opt/python/bin/python3','-c',source,n).stdout) for n in 'AB']
        before=round_counts()
        if admin('run-link','--link-id','AB',checked=False).returncode==0:
            raise TestFailure('pending agreement allowed a QKD round')
        if round_counts()!=before: raise TestFailure('blocked request armed a new QKD session')
        print('PASS: node restart preserved blocking; rejected run-link created no new QKD sessions',flush=True)
        control('reconcile')
        record=agreed(status())
        if record['version']!=marked['version'] or record['parameters']['loss_probability']!=patch['loss_probability']:
            raise TestFailure('reconcile did not finish the original proposal')
        print('PASS: controller reconciled the original version consistently at both endpoints',flush=True)
    finally:
        try:
            if container: docker('rm','-f',container)
        finally:
            try:
                if restore_node:
                    runner.checked('start','node-b')
                    runner.wait_network()
            finally:
                if restore_policy:
                    current=status()['controller']['desired_links']['AB']
                    if current['pending'] or current['blocked']: control('reconcile')
                    control('configure',original['parameters'])
    restored=agreed(status())
    if restored['parameters']!=original['parameters']: raise TestFailure('original channel policy was not restored')
    outcomes=[json.loads(admin('run-link','--link-id','AB').stdout)['result'] for _ in range(3)]
    if not any(r.get('state')=='complete' and r.get('kma_state')=='available' for r in outcomes):
        raise TestFailure('restored link did not produce usable keys')
    runner.relay()
    print('PASS: original policy restored; fresh QKD and SAE relay work. No keys printed.')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose',type=Path,default=Path(__file__).resolve().parents[1]/'dist/qkdn-docker/compose.json')
    args=parser.parse_args()
    try:
        run(args.compose.resolve())
        return 0
    except TestFailure as error:
        print('FAIL: '+str(error),file=sys.stderr)
        return 1
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        print('FAIL: configuration interruption check failed; inspect AB link control and saved original policy.',file=sys.stderr)
        return 1


if __name__=='__main__': sys.exit(main())
