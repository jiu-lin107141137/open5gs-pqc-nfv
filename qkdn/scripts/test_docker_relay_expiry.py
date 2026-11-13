#!/usr/bin/env python3
"""Delay a real relay hop past expiry in the isolated qkdn-relay-expiry project."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from test_docker_simulation import Runner, TestFailure


WRAPPER = r'''
import json, os, threading, time
from pathlib import Path
from distributed_qkdn.node.km.relay import Relay
original = Relay.call
marker = Path(os.environ['QKDN_EXPIRY_MARKER'])
guard = threading.Lock()
used = False
def delayed(self, node, operation, payload):
    global used
    inject = False
    with guard:
        if self.node=='B' and node=='C' and operation=='forward' and not used:
            used = True
            inject = True
    if not inject: return original(self, node, operation, payload)
    with self.store.lock:
        plan = json.loads(self.store.db.execute('SELECT plan FROM relays WHERE id=?', (payload['tx'],)).fetchone()[0])
        expires = max(self.store._row(ident)['expires'] for ident in plan['ids'][-1])
    remaining = expires-time.time()+1.5
    if not 0 < remaining <= 16: raise ValueError('unexpected expiry test lifetime')
    time.sleep(remaining)
    record = {'tx': payload['tx'], 'attempted_after_expiry': time.time()>expires, 'rejected': False}
    try:
        result = original(self, node, operation, payload)
    except (OSError, RuntimeError, ValueError):
        record['rejected'] = True
        raise
    finally:
        with marker.open('w') as stream:
            json.dump(record, stream); stream.flush(); os.fsync(stream.fileno())
    return result
Relay.call = delayed
from distributed_qkdn.deployment.__main__ import main
main(['run','--bundle','/bundle'])
'''

AUDIT = r'''
import json, sqlite3, sys
node, tx = sys.argv[1:]
db = sqlite3.connect('file:/state/'+node+'/km.sqlite3?mode=ro', uri=True)
row = db.execute('SELECT plan,state FROM relays WHERE id=?', (tx,)).fetchone()
assert row
plan = json.loads(row[0])
keys = [r for batch in plan['ids'] for ident in batch for r in db.execute('SELECT state,material IS NULL FROM keys WHERE id=?',(ident,))]
grants = db.execute('SELECT COUNT(*) FROM grants WHERE reservation=?',(tx,)).fetchone()[0]
print(json.dumps({'state':row[1], 'keys':[list(r) for r in keys], 'grants':grants}))
'''

INVENTORY = r'''
import json, sqlite3, sys, time
db = sqlite3.connect('file:/state/'+sys.argv[1]+'/km.sqlite3?mode=ro',uri=True)
rows = db.execute("SELECT link,id FROM keys WHERE state='available' AND expires>? ORDER BY created DESC LIMIT 128",
                  (time.time()+8,))
result = {}
for link, ident in rows: result.setdefault(link,[]).append(ident)
print(json.dumps(result))
'''


def paired_inventory_ready(inventories):
    return (len(set(inventories['A'].get('AB', [])) & set(inventories['B'].get('AB', []))) >= 2
            and len(set(inventories['B'].get('BC', [])) & set(inventories['C'].get('BC', []))) >= 1)


def validate_failed_forward(response):
    code = response.get('result', {}).get('code')
    if code != 'relay_outcome_uncertain':
        known = {'relay_no_paired_route', 'relay_admission_full', 'relay_admission_timeout',
                 'relay_unavailable_or_uncertain', 'relay_journal_full'}
        reason = code if isinstance(code, str) and code in known else 'unclassified'
        raise TestFailure('relay failed before confirmed forwarding: '+reason, reason)


def prepare_inventory(runner, wait=time.sleep):
    """Align short-lived test supplies without changing TTL or editing key records."""
    paused=[]
    def control(link,action):
        runner.checked('exec','-T','manager','bash','/bundle/admin.sh','control-link',
                       '--link-id',link,'--action',action)
    try:
        for link in ('AB','BC'):
            paused.append(link)
            control(link,'pause')
        print('Refreshing isolated test inventory: waiting for the 12-second key lifetime...',flush=True)
        wait(12.25)
    finally:
        # Restore both gates even when a command/interruption fails part way.
        failure=None
        for link in paused:
            try: control(link,'resume')
            except (TestFailure,OSError,subprocess.SubprocessError) as error: failure=error
        if failure: raise failure
    # Independent diagnostic rounds, not retries of a consuming SAE request.
    for link in ('AB','AB','BC'):
        runner.checked('exec','-T','manager','bash','/bundle/admin.sh','run-link','--link-id',link)


def run(compose):
    topology = json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    if (json.loads(compose.read_text())['name'] != 'qkdn-relay-expiry'
            or topology['km']['key_ttl_seconds'] != 12 or topology['km']['reservation_ttl_seconds'] <= 12
            or {n['id'] for n in topology['nodes']} != {'A','B','C'}):
        raise TestFailure('requires the dedicated 12-second qkdn-relay-expiry project')
    runner = Runner(compose, 180)
    runner.wait_network()
    status = runner.checked('exec','-T','manager','bash','/bundle/admin.sh','status').stdout
    reports = {r['target']:r['result'] for r in (json.loads(line) for line in status.splitlines() if line.strip())}
    controls = reports[topology['controller']['id']]['desired_links']
    if (not topology.get('generation',{}).get('enabled',True)
            or any(controls[name]['mode']!='running' or controls[name]['pending'] or controls[name]['blocked']
                   for name in ('AB','BC'))):
        raise TestFailure('isolated expiry links must initially be running without pending updates')
    container, restore = None, False
    marker = '/state/relay-expiry-test-'+uuid.uuid4().hex+'.json'
    def docker(*args):
        response = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=60)
        if response.returncode: raise TestFailure('relay expiry Docker operation failed')
        return response.stdout
    def wait_inventory():
        prepare_inventory(runner)
        print('Waiting for fresh paired AB/BC inventory...',flush=True)
        deadline = time.monotonic()+90
        while True:
            inventories = {}
            for node in 'ABC':
                if node=='B' and container: raw = docker('exec',container,'/opt/python/bin/python3','-c',INVENTORY,node)
                else: raw = runner.checked('exec','-T','node-'+node.lower(),'/opt/python/bin/python3','-c',INVENTORY,node).stdout
                inventories[node] = json.loads(raw)
            if paired_inventory_ready(inventories): break
            if time.monotonic()>=deadline:
                raise TestFailure('fresh paired inventory did not become available after refresh', 'relay_expiry_inventory_timeout')
            time.sleep(1)
    wait_inventory()
    runner.relay()
    try:
        restore = True
        runner.checked('stop','node-b')
        response = runner.checked('run','--rm','-d','--no-deps','--use-aliases',
            '-e','PYTHONPATH=/bundle/app','-e','OPENSSL_CONF=/bundle/openssl.cnf',
            '-e','QKDN_EXPIRY_MARKER='+marker,'--entrypoint','/opt/python/bin/python3','node-b','-c',WRAPPER)
        candidate = response.stdout.strip()
        if not re.fullmatch(r'[0-9a-f]{12,64}',candidate): raise TestFailure('invalid fault container ID')
        container = candidate
        deadline = time.monotonic()+60
        while True:
            try:
                docker('exec',container,'bash','/bundle/check.sh','--network')
                runner.checked('exec','-T','node-a','bash','/bundle/check.sh','--network')
                break
            except TestFailure:
                if time.monotonic()>=deadline: raise
                time.sleep(1)
        wait_inventory()
        code, response = runner.sae('sae-sae-a','get','--peer-sae','SAE-C')
        if not code or response.get('status')!=503 or 'keys' in response.get('result',{}):
            raise TestFailure('delayed relay must return HTTP 503 without keys')
        validate_failed_forward(response)
        print('PASS: delayed relay returned HTTP 503 without an SAE key',flush=True)
        deadline = time.monotonic()+25
        while True:
            raw = docker('exec',container,'/opt/python/bin/python3','-c',
                "from pathlib import Path; p=Path("+repr(marker)+"); print(p.read_text() if p.exists() else '{}')")
            record = json.loads(raw)
            if record: break
            if time.monotonic()>=deadline: raise TestFailure('delayed-hop completion marker missing', 'relay_expiry_marker_missing')
            time.sleep(1)
        if not record['attempted_after_expiry'] or not record['rejected']:
            raise TestFailure('expired-hop rejection was not confirmed', 'relay_expiry_hop_not_rejected')
        tx = record['tx']
        for node in 'ABC':
            deadline = time.monotonic()+6
            while True:
                if node=='B': raw = docker('exec',container,'/opt/python/bin/python3','-c',AUDIT,node,tx)
                else: raw = runner.checked('exec','-T','node-'+node.lower(),'/opt/python/bin/python3','-c',AUDIT,node,tx).stdout
                audit = json.loads(raw)
                expected = 'expired' if node=='C' else 'consumed'
                if audit['grants']:
                    raise TestFailure('expired relay unexpectedly created a grant', 'relay_expiry_unexpected_grant')
                if audit['keys'] and all(row == [expected,1] for row in audit['keys']): break
                # Independent heartbeat maintenance commits expiry even when a
                # rejected forwarding transaction rolled back its local changes.
                if time.monotonic()>=deadline: raise TestFailure('expired relay key/grant audit failed at '+node, 'relay_expiry_key_audit_failed')
                time.sleep(.5)
        print('PASS: forwarding attempted after key expiry was rejected; no grants; consumed/expired material stays unavailable',flush=True)
    finally:
        try:
            if container:
                docker('rm','-f',container)
                container = None
        finally:
            if restore: runner.checked('start','node-b')
    runner.wait_network()
    wait_inventory()
    runner.relay()
    print('PASS: fresh relay delivery works after normal B is restored. No keys printed.')


def inspect_latest(compose):
    runner = Runner(compose, 180)
    source = '''
import json, sqlite3, time
from pathlib import Path
db = sqlite3.connect('file:/state/B/km.sqlite3?mode=ro',uri=True)
row = db.execute('SELECT plan FROM relays ORDER BY rowid DESC LIMIT 1').fetchone()
plan = json.loads(row[0]) if row else None
record = {}
for path in sorted(Path('/state').glob('relay-expiry-test-*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
    candidate = json.loads(path.read_text())
    if plan and candidate.get('tx') == plan['tx']:
        record = candidate
        break
print(json.dumps({'tx':plan['tx'] if plan else None, 'marker_found':bool(record),
    'attempted_after_expiry':record.get('attempted_after_expiry'), 'rejected':record.get('rejected'),
    'seconds_since_plan_expiry':round(time.time()-plan['expires'],2) if plan else None}))
'''
    response = runner.checked('exec','-T','node-b','/opt/python/bin/python3','-c',source)
    record = json.loads(response.stdout)
    tx = record.pop('tx')
    report = {'previous_attempt': record, 'nodes': {}}
    if tx:
        for node in 'ABC':
            try:
                raw = runner.checked('exec','-T','node-'+node.lower(),'/opt/python/bin/python3','-c',AUDIT,node,tx).stdout
                report['nodes'][node] = json.loads(raw)
            except TestFailure:
                report['nodes'][node] = {'inspection': 'unavailable'}
    print(json.dumps(report,indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose',type=Path,default=Path(__file__).resolve().parents[1]/'dist/qkdn-relay-expiry/compose.json')
    parser.add_argument('--inspect-last', action='store_true', help='read only metadata from the previous attempt')
    args=parser.parse_args()
    try:
        if args.inspect_last: inspect_latest(args.compose.resolve())
        else: run(args.compose.resolve())
        return 0
    except TestFailure as error:
        print('FAIL: '+str(error),file=sys.stderr)
        print('DIAGNOSTIC: '+error.code,file=sys.stderr,flush=True)
        return 1
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        print('FAIL: isolated relay expiry check failed; inspect test project health and key inventory.',file=sys.stderr)
        return 1


if __name__=='__main__': sys.exit(main())
