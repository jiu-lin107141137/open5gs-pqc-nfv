"""Direct SAE delivery faults across real Docker/PQC connections."""
import json
import re
import subprocess
import time
import uuid


WRAPPER = r'''
import json, os, threading
from pathlib import Path
from distributed_qkdn.node.km.delivery import Delivery
original = Delivery.__init__
marker = Path(os.environ['QKDN_TEST_MARKER'])
phase = os.environ['QKDN_TEST_PHASE']
guard = threading.Lock()
def initialize(self, *args, **kwargs):
    original(self, *args, **kwargs)
    factory = self.client_factory
    class Client:
        def __init__(client, target):
            client.real = factory(target)
        def request(client, target, rp, operation, payload):
            result = client.real.request(target, rp, operation, payload)
            if self.node == 'A' and target == 'B' and rp == 'delivery' and operation == phase:
                with guard:
                    if not marker.exists():
                        marker.write_text(json.dumps(payload['plan']))
                        raise ConnectionError('test-only: discarded direct acknowledgment')
            return result
        def shutdown(client): client.real.shutdown()
    self.client_factory = Client
Delivery.__init__ = initialize
from distributed_qkdn.deployment.__main__ import main
main(['run', '--bundle', '/bundle'])
'''

AUDIT = r'''
import json, sqlite3, sys
node, tx = sys.argv[1:]
db = sqlite3.connect('file:/state/'+node+'/km.sqlite3?mode=ro', uri=True)
row = db.execute('SELECT plan,state FROM deliveries WHERE id=?', (tx,)).fetchone()
assert row
plan = json.loads(row[0])
states = [db.execute('SELECT state FROM keys WHERE id=?', (ident,)).fetchone()[0] for ident in plan['ids']]
grants = dict(db.execute('SELECT state,COUNT(*) FROM grants WHERE reservation=? GROUP BY state', (tx,)))
print(json.dumps({'state': row[1], 'keys': states, 'grants': grants}))
'''


def run_direct(runner, failure):
    from test_docker_simulation import matching_keys

    def delivery():
        code, master = runner.sae('sae-sae-a', 'get', '--peer-sae', 'SAE-B')
        if code or master.get('status') != 200:
            raise failure('Direct allocation failed; wait for inventory and rerun explicitly.')
        ident = master['result']['keys'][0]['key_ID']
        code, slave = runner.sae('sae-sae-b', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', ident)
        if code or not matching_keys(master, slave):
            raise failure('Direct SAE keys did not match.')
        code, repeated = runner.sae('sae-sae-b', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', ident)
        if not code or repeated.get('status') != 400:
            raise failure('Direct repeated retrieval was not rejected.')
        print('PASS: matching direct SAE keys; repeated retrieval rejected', flush=True)

    delivery()
    for phase in ('prepare', 'commit'):
        container = None
        stopped = False
        marker = '/state/direct-fault-'+uuid.uuid4().hex+'.json'
        def docker(*args):
            try:
                result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=90)
            except (OSError, subprocess.TimeoutExpired):
                raise failure('Direct fault Docker command failed or timed out.') from None
            if result.returncode:
                raise failure('Direct fault container operation failed.')
            return result.stdout

        def audit(node, tx):
            if node == 'A':
                raw = docker('exec', container, '/opt/python/bin/python3', '-c', AUDIT, node, tx)
            else:
                raw = runner.checked('exec', '-T', 'node-b', '/opt/python/bin/python3', '-c', AUDIT, node, tx).stdout
            return json.loads(raw)

        try:
            stopped = True
            runner.checked('stop', 'node-a')
            response = runner.checked('run', '-d', '--no-deps', '--use-aliases',
                '-e', 'PYTHONPATH=/bundle/app', '-e', 'OPENSSL_CONF=/bundle/openssl.cnf',
                '-e', 'QKDN_TEST_PHASE='+phase, '-e', 'QKDN_TEST_MARKER='+marker,
                '--entrypoint', '/opt/python/bin/python3', 'node-a', '-c', WRAPPER)
            candidate = response.stdout.strip()
            if not re.fullmatch(r'[0-9a-f]{12,64}', candidate):
                raise failure('Cannot identify direct fault container.')
            container = candidate
            deadline = time.monotonic()+runner.timeout
            while True:
                try:
                    docker('exec', container, 'bash', '/bundle/check.sh', '--network')
                    runner.checked('exec', '-T', 'node-b', 'bash', '/bundle/check.sh', '--network')
                    break
                except failure:
                    if time.monotonic() >= deadline: raise failure('Direct fault readiness timed out.')
                    time.sleep(2)
            code, response = runner.sae('sae-sae-a', 'get', '--peer-sae', 'SAE-B')
            if not code or response.get('status') != 503 or 'keys' in response.get('result', {}):
                raise failure('Direct lost acknowledgment did not fail closed.')
            plan = json.loads(docker('exec', container, '/opt/python/bin/python3', '-c',
                                    'from pathlib import Path; print(Path('+repr(marker)+').read_text())'))
            tx = plan['tx']
            source, target = audit('A', tx), audit('B', tx)
            if source != {'state': 'uncertain', 'keys': ['uncertain'], 'grants': {}}:
                raise failure('Unexpected direct source state after lost acknowledgment.')
            if phase == 'commit' and target != {'state': 'committed', 'keys': ['consumed'], 'grants': {'ready': 1}}:
                raise failure('Commit fault did not create the expected orphan grant.')
            print('PASS: lost direct '+phase+' acknowledgment returned 503 without keys', flush=True)
            print('Waiting for automatic direct recovery (first-observation grace plus sweep)...', flush=True)
            deadline = time.monotonic()+runner.timeout
            while True:
                target = audit('B', tx)
                expected = {'state': 'uncertain', 'keys': ['consumed' if phase == 'commit' else 'uncertain'],
                            'grants': {'uncertain': 1} if phase == 'commit' else {}}
                if target == expected: break
                if time.monotonic() >= deadline: raise failure('Direct automatic recovery deadline exceeded.')
                time.sleep(5)
            code, response = runner.sae('sae-sae-b', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', plan['outputs'][0])
            if not code or response.get('status') != 400:
                raise failure('Recovered direct grant remained retrievable.')
            delivery()
            if audit('A', tx)['keys'] != ['uncertain'] or audit('B', tx) != expected:
                raise failure('Interrupted direct resources changed after fresh delivery.')
            print('PASS: direct '+phase+' recovery; orphan unavailable, key states preserved, fresh delivery works', flush=True)
        finally:
            try:
                if container: docker('rm', '-f', container)
            finally:
                if stopped: runner.checked('start', 'node-a')
        runner.wait_network()
    print('PASS: direct-delivery Docker recovery tests completed. No key material printed.', flush=True)
