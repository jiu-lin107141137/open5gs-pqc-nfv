"""Test-only process wrappers. Never copied into production bundles or images."""
import json
from pathlib import Path
import re
import subprocess
import time
import uuid


WRAPPER = r'''
import json, os, signal, threading
from pathlib import Path
phase = os.environ['QKDN_TEST_PHASE']
marker = Path(os.environ['QKDN_TEST_MARKER'])
guard = threading.Lock()
if phase == 'prepare':
    from distributed_qkdn.manager.relay import RelayController as Class
    method = 'rpc'
else:
    from distributed_qkdn.node.km.relay import Relay as Class
    method = 'call'
original = getattr(Class, method)
def injected(self, node, operation, payload):
    result = original(self, node, operation, payload)
    if node == 'C' and operation == phase:
        with guard:
            if not marker.exists():
                tx = payload['plan']['tx'] if phase == 'prepare' else payload['tx']
                with marker.open('w') as stream:
                    json.dump({'tx': tx}, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                if os.environ.get('QKDN_TEST_CRASH') == '1':
                    os.kill(os.getpid(), signal.SIGKILL)
                # C committed and replied over real PQC sockets. Discard that
                # successful result at the caller to model a lost acknowledgment.
                raise ConnectionError('test-only: discarded successful relay acknowledgment')
    return result
setattr(Class, method, injected)
from distributed_qkdn.deployment.__main__ import main
main(['run', '--bundle', '/bundle'])
'''

AUDIT = r'''
import json, sqlite3, sys
node, tx = sys.argv[1:]
db = sqlite3.connect('file:/state/'+node+'/km.sqlite3?mode=ro', uri=True)
row = db.execute('SELECT plan,state FROM relays WHERE id=?', (tx,)).fetchone()
assert row is not None
plan = json.loads(row[0])
ids = [ident for batch in plan['ids'] for ident in batch]
states = [r[0] for ident in ids for r in db.execute('SELECT state FROM keys WHERE id=?', (ident,))]
grants = db.execute('SELECT COUNT(*) FROM grants WHERE reservation=?', (tx,)).fetchone()[0]
grant_states = dict(db.execute('SELECT state,COUNT(*) FROM grants WHERE reservation=? GROUP BY state', (tx,)))
material_count = db.execute('SELECT COUNT(*) FROM grants WHERE reservation=? AND material IS NOT NULL', (tx,)).fetchone()[0]
print(json.dumps({'state': row[1], 'keys': states, 'grants': grants, 'grant_states': grant_states,
                  'grant_material_count': material_count}))
'''


def retired_orphan(data, acknowledged):
    # Expiry may legitimately win the race against the recovery grace period.
    # Still require the controller's durable all-node acknowledgment marker.
    return (acknowledged is True and data.get('grant_states') in ({'uncertain': 1}, {'expired': 1})
            and data.get('grant_material_count') == 0)


def restore_service(runner, service):
    runner.checked('start', service)
    if service == 'manager':
        compose = json.loads(Path(runner.command[-1]).read_text())
        if 'dashboard' in compose['services']:
            # Reattach the viewer to the restored manager network namespace.
            runner.checked('up', '-d', '--no-deps', '--force-recreate', 'dashboard')


def run_fault(runner, phase, failure, crash=False, recover=False):
    """Temporarily replace one service, preserving its bundle, network and volume."""
    service = 'manager' if phase == 'prepare' else 'node-b'
    marker = '/state/relay-fault-'+uuid.uuid4().hex+'.json'
    container = None
    stopped = False

    def docker(*args):
        try:
            result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired):
            raise failure('Fault-test Docker command failed or timed out.') from None
        if result.returncode:
            raise failure('Fault-test container operation failed; inspect Docker status.')
        return result.stdout

    def execute(target, code, *args):
        if target == service and container:
            return docker('exec', container, '/opt/python/bin/python3', '-c', code, *args)
        return runner.checked('exec', '-T', target, '/opt/python/bin/python3', '-c', code, *args).stdout

    try:
        stopped = True
        runner.checked('stop', service)
        result = runner.checked('run', '-d', '--no-deps', '--use-aliases',
            '-e', 'PYTHONPATH=/bundle/app', '-e', 'OPENSSL_CONF=/bundle/openssl.cnf',
            '-e', 'QKDN_TEST_PHASE='+phase, '-e', 'QKDN_TEST_MARKER='+marker,
            '-e', 'QKDN_TEST_CRASH='+('1' if crash else '0'),
            '--entrypoint', '/opt/python/bin/python3', service, '-c', WRAPPER)
        candidate = result.stdout.strip()
        if not re.fullmatch(r'[0-9a-f]{12,64}', candidate):
            raise failure('Could not identify temporary fault container.')
        container = candidate
        # Node checks include the manager and adjacent nodes. Use the temporary
        # B directly, because compose exec addresses the stopped normal B.
        deadline = time.monotonic()+runner.timeout
        while True:
            try:
                for node in ('node-a', 'node-b', 'node-c'):
                    if node == service:
                        docker('exec', container, 'bash', '/bundle/check.sh', '--network')
                    else:
                        runner.checked('exec', '-T', node, 'bash', '/bundle/check.sh', '--network')
                break
            except failure:
                if time.monotonic() >= deadline:
                    raise failure('Fault-test service readiness deadline exceeded.')
                time.sleep(2)
        code, response = runner.sae('sae-sae-a', 'get', '--peer-sae', 'SAE-C')
        if not code or response.get('status') != 503 or 'keys' in response.get('result', {}):
            raise failure('Interrupted relay did not fail closed with HTTP 503.')
        if crash:
            exit_code = docker('wait', container).strip()
            if exit_code != '137':
                raise failure('Fault process did not exit from SIGKILL as expected.')
            docker('rm', container)
            container = None
            runner.checked('start', service)
            if phase == 'prepare':
                # Manager recovery persists its uncertain journal. Node recovery
                # independently quarantines the still-prepared reservations.
                runner.checked('restart', 'node-a', 'node-b', 'node-c')
            runner.wait_network()
        try:
            record = json.loads(execute(service,
                'from pathlib import Path; print(Path('+repr(marker)+').read_text())'))
            tx = record['tx']
        except (ValueError, KeyError, TypeError):
            raise failure('No committed-remote-operation fault marker found.') from None
        for node in 'ABC':
            data = json.loads(execute('node-'+node.lower(), AUDIT, node, tx))
            expected = 'uncertain' if phase == 'prepare' or node != 'C' else 'done'
            expected_key = 'uncertain' if phase == 'prepare' else 'consumed'
            if (data['state'] != expected or not data['keys']
                    or any(s != expected_key for s in data['keys'])
                    or data['grants'] != (1 if phase == 'forward' and node == 'C' else 0)):
                raise failure('Unexpected interrupted-relay lifecycle or grants at node '+node)
        # Audit the durable controller decision, not just its in-memory status.
        controller = json.loads(execute('manager',
            "import json, pathlib; print(pathlib.Path('/state/controller/relays/'+"
            +repr(tx)+"+'.json').read_text())"))
        if controller['state'] != 'uncertain':
            raise failure('Controller failed to persist uncertain relay outcome.')
        label = 'crash after '+phase+' commit' if crash else 'lost '+phase+' acknowledgment'
        print('PASS: '+label+'; HTTP 503, durable uncertain outcome, '
              'and expected key/grant states on A/B/C', flush=True)
        # No more fault injections: wrapper is one-shot. Verify fresh work can
        # proceed while the failed transaction remains quarantined/consumed.
        runner.relay()
        for node in 'ABC':
            data = json.loads(execute('node-'+node.lower(), AUDIT, node, tx))
            if any(s != ('uncertain' if phase == 'prepare' else 'consumed') for s in data['keys']):
                raise failure('Failed relay resources changed after fresh delivery.')
        print('PASS: fresh relay succeeds; interrupted relay resources remain unavailable', flush=True)
        if recover and phase == 'forward':
            print('Waiting for automatic orphan-grant retirement (60-second grace plus sweep)...', flush=True)
            deadline = time.monotonic()+runner.timeout
            while True:
                data = json.loads(execute('node-c', AUDIT, 'C', tx))
                acknowledged = json.loads(execute('manager',
                    "import json; from pathlib import Path; print(json.dumps(Path('/state/controller/relays/recovered/' + "
                    +repr(tx)+" + '.json').is_file()))"))
                if retired_orphan(data, acknowledged):
                    break
                if time.monotonic() >= deadline:
                    # Values are fixed lifecycle names and booleans, never keys.
                    state = next(iter(data.get('grant_states', {})), 'missing')
                    state = state if state in ('ready', 'uncertain', 'expired', 'delivered', 'pending') else 'unknown'
                    print('Orphan audit: state='+state+', recovery_acknowledged='+str(acknowledged is True), flush=True)
                    raise failure('Automatic orphan-grant retirement deadline exceeded; update Docker bundle sources.')
                time.sleep(5)
            code, response = runner.sae('sae-sae-c', 'retrieve', '--peer-sae', 'SAE-A',
                                        '--key-id', controller['plan']['outputs'][0])
            if code == 0 or response.get('status') != 400:
                raise failure('Retired orphan grant was still retrievable.')
            for node in 'ABC':
                data = json.loads(execute('node-'+node.lower(), AUDIT, node, tx))
                if any(state != 'consumed' for state in data['keys']):
                    raise failure('Automatic recovery changed consumed hop keys.')
            print('PASS: automatic recovery acknowledged; orphan unavailable with cleared material; retrieval rejected; hop keys remain consumed', flush=True)
    finally:
        try:
            if container:
                docker('rm', '-f', container)
        finally:
            if stopped:
                restore_service(runner, service)
