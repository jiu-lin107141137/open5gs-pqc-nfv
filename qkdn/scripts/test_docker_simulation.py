#!/usr/bin/env python3
"""Exercise the Docker relay and graceful restart without printing key material."""
import argparse
import base64
import hmac
import json
from pathlib import Path
import subprocess
import sys
import time


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from distributed_qkdn.common.failures import TEST_FAILURE_CODES as FAILURE_CODES


class TestFailure(Exception):
    def __init__(self, message, code='test_check_failed'):
        super().__init__(message)
        if message == 'Automatic orphan-grant retirement deadline exceeded; update Docker bundle sources.':
            code = 'orphan_retirement_timeout'
        code = {
            'No suitable paired AB keys; verify generation, TTL, and available inventory.': 'inventory_no_suitable_keys',
            'Healthy control key changed; avoid concurrent SAE allocations.': 'inventory_control_changed',
            'Unexpected asymmetric target lifecycle state.': 'inventory_target_changed',
            'Inventory recovery deadline exceeded; inspect controller sweep health and deployed recovery sources.': 'inventory_recovery_timeout',
            'Unexpected A inventory before peer restart; avoid concurrent SAE allocations.': 'inventory_pre_restart_state_changed',
        }.get(message, code)
        self.code = code if isinstance(code, str) and code in FAILURE_CODES else 'test_check_failed'


# Executed only while B is stopped, against its existing volume. This uses the
# production Store API and its exclusive lease; no raw key material is read.
CRASH_SETUP = '''
import json, os, signal, time, uuid
from pathlib import Path
from distributed_qkdn.node.km.store import Store
config = json.loads(Path('/bundle/deployment.json').read_text())
links = {l['id']: l['rx'] if l['tx']=='B' else l['tx']
         for l in config['links'] if 'B' in (l['tx'], l['rx'])}
s = Store('/state/B/km.sqlite3', 'B', links, config.get('km'))
rows = s.db.execute("SELECT id FROM keys WHERE state='available' AND expires>? LIMIT 1",
                    (time.time()+120,)).fetchall()
if not rows:
    raise SystemExit(3)
ident = rows[0]['id']
transaction = 'crash-test-'+str(uuid.uuid4())
s.reserve(ident, transaction)
print(json.dumps({'id': ident, 'transaction': transaction}), flush=True)
os.kill(os.getpid(), signal.SIGKILL)
'''

CRASH_VERIFY = '''
import json, sys
from pathlib import Path
from distributed_qkdn.node.km.store import Store
config = json.loads(Path('/bundle/deployment.json').read_text())
links = {l['id']: l['rx'] if l['tx']=='B' else l['tx']
         for l in config['links'] if 'B' in (l['tx'], l['rx'])}
s = Store('/state/B/km.sqlite3', 'B', links, config.get('km'))
ident, transaction = sys.argv[1:]
assert s.db.execute('SELECT state FROM keys WHERE id=?', (ident,)).fetchone()[0]=='uncertain'
for operation in (s.reserve, s.consume):
    try:
        operation(ident, transaction)
    except ValueError:
        pass
    else:
        raise RuntimeError('quarantined key reused')
s.close()
print('quarantine verified')
'''


def matching_keys(master, slave):
    try:
        left = master['result']['keys']
        right = slave['result']['keys']
        return (master['status'] == slave['status'] == 200
                and len(left) == len(right) == 1
                and left[0]['key_ID'] == right[0]['key_ID']
                and len(base64.b64decode(left[0]['key'], validate=True)) == 32
                and hmac.compare_digest(left[0]['key'], right[0]['key']))
    except (KeyError, TypeError, ValueError):
        return False


def pqc(evidence):
    return (evidence.get('version') == 'TLSv1.3'
            and evidence.get('group') == 'X25519MLKEM768'
            and evidence.get('peer_signature') == 'ML-DSA-65'
            and evidence.get('local_signature') == 'ML-DSA-65')


class Runner:
    def __init__(self, compose, timeout):
        self.command = ['docker', 'compose', '-f', str(compose)]
        self.timeout = timeout
        self.nodes = [name for name in json.loads(Path(compose).read_text())['services'] if name.startswith('node-')]

    def call(self, *arguments):
        try:
            return subprocess.run(self.command+list(arguments), capture_output=True,
                                  text=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired):
            raise TestFailure('Docker command failed or timed out; inspect container logs separately.') from None

    def checked(self, *arguments):
        result = self.call(*arguments)
        if result.returncode:
            raise TestFailure('Docker operation failed; check sudo access and container status.', 'docker_operation_failed')
        return result

    def wait_network(self):
        deadline = time.monotonic()+self.timeout
        while time.monotonic() < deadline:
            ready = True
            for service in self.nodes:
                response = self.call('exec', '-T', service, 'bash', '/bundle/check.sh', '--network')
                try:
                    data = json.loads(response.stdout)
                    reports = data['network']
                    ready &= (response.returncode == 0 and bool(reports)
                              and all(pqc(r['tls']) for r in reports))
                except (ValueError, KeyError, TypeError):
                    ready = False
            if ready:
                print('PASS: all node network checks use authenticated PQC TLS', flush=True)
                return
            time.sleep(2)
        raise TestFailure('Network readiness deadline exceeded.', 'network_readiness_timeout')

    def sae(self, service, *arguments):
        response = self.call('run', '--rm', '-T', service, *arguments)
        try:
            data = json.loads(response.stdout)
        except ValueError:
            raise TestFailure('SAE command returned no valid response; it was not retried.', 'key_response_invalid') from None
        if not pqc(data.get('tls', {})):
            raise TestFailure('SAE connection did not report the required PQC policy.')
        return response.returncode, data

    def relay(self):
        # Consuming calls run exactly once: an ambiguous response must not trigger
        # automatic retry. Wait for generation before invoking this test.
        code, master = self.sae('sae-sae-a', 'get', '--peer-sae', 'SAE-C')
        if code or master.get('status') != 200:
            reason = master.get('result', {}).get('code', 'test_check_failed')
            raise TestFailure('Key allocation failed; wait for paired inventory and rerun explicitly.', reason)
        try:
            ident = master['result']['keys'][0]['key_ID']
        except (KeyError, IndexError, TypeError):
            raise TestFailure('Allocation returned an invalid key record.') from None
        code, slave = self.sae('sae-sae-c', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', ident)
        if code or not matching_keys(master, slave):
            reason = slave.get('result', {}).get('code', 'key_delivery_mismatch') if code else 'key_delivery_mismatch'
            if code:
                reason = self.grant_failure(ident) or reason
            raise TestFailure('Relay endpoints did not return matching 256-bit keys.', reason)
        code, repeated = self.sae('sae-sae-c', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', ident)
        if code == 0 or repeated.get('status') != 400 or 'keys' in repeated.get('result', {}):
            raise TestFailure('Repeated retrieval was not rejected as expected.')
        print('PASS: matching relay keys; second retrieval rejected', flush=True)

    def grant_failure(self, ident):
        # Read metadata only, after failure; do not retry key retrieval.
        source = '''
import json, sqlite3, sys, time
db = sqlite3.connect('file:/state/C/km.sqlite3?mode=ro', uri=True)
r = db.execute('SELECT state,expires,master,slave FROM grants WHERE id=?', (sys.argv[1],)).fetchone()
print(json.dumps(None if r is None else {'state':r[0], 'expired':r[1]<=time.time(),
    'pair_matches':r[2:] == ('SAE-A','SAE-C')}))
'''
        try:
            result = self.call('exec', '-T', 'node-c', '/opt/python/bin/python3', '-c', source, ident)
            if result.returncode: return None
            record = json.loads(result.stdout)
            if record is None: return 'grant_missing_at_destination'
            if not record['pair_matches']: return 'grant_sae_pair_mismatch'
            if record['expired'] or record['state'] == 'expired': return 'grant_expired_before_retrieval'
            if record['state'] == 'delivered': return 'grant_already_delivered'
            if record['state'] == 'uncertain': return 'grant_quarantined_before_retrieval'
        except (OSError, ValueError, KeyError, TypeError, TestFailure):
            pass
        return None

    def interrupted_reservation(self):
        args = ['run', '--rm', '--no-deps', '-T', '-e', 'PYTHONPATH=/bundle/app',
                '--entrypoint', '/opt/python/bin/python3', 'node-b', '-c']
        result = self.call(*args, CRASH_SETUP)
        if result.returncode != 137:
            raise TestFailure('Reservation crash setup failed; requires an available B key with >120s lifetime.')
        try:
            record = json.loads(result.stdout)
            ident, transaction = record['id'], record['transaction']
        except (ValueError, KeyError, TypeError):
            raise TestFailure('Crash setup did not confirm a committed reservation.') from None
        self.checked(*args, CRASH_VERIFY, ident, transaction)
        print('PASS: SIGKILL after reservation; recovery quarantines it and rejects reserve/consume', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose', type=Path,
                        default=Path(__file__).resolve().parents[1]/'dist/qkdn-docker/compose.json')
    parser.add_argument('--timeout', type=int, default=180)
    parser.add_argument('--crash', action='store_true',
                        help='SIGKILL B and a reservation helper; quarantines one existing B key')
    parser.add_argument('--lost-ack', action='store_true',
                        help='test discarded successful relay prepare and forward acknowledgments')
    parser.add_argument('--relay-crash', action='store_true',
                        help='SIGKILL manager/B after remote relay prepare/forward commit')
    parser.add_argument('--recovery', action='store_true',
                        help='lost-ack tests plus automatic orphan-grant retirement')
    parser.add_argument('--inventory-recovery', action='store_true',
                        help='inject asymmetric AB inventory and verify automatic quarantine')
    parser.add_argument('--direct-recovery', action='store_true',
                        help='direct A/B prepare/commit acknowledgment faults and recovery')
    args = parser.parse_args()
    if sum((args.crash, args.lost_ack, args.relay_crash, args.recovery, args.inventory_recovery, args.direct_recovery)) > 1:
        parser.error('run each fault/recovery mode separately')
    runner = Runner(args.compose.resolve(), args.timeout)
    restart_needed = False
    try:
        runner.wait_network()
        if args.direct_recovery:
            from docker_direct_recovery import run_direct
            run_direct(runner, TestFailure)
            return 0
        runner.relay()
        if args.inventory_recovery:
            from docker_inventory_recovery import run_inventory
            run_inventory(runner, TestFailure)
            return 0
        if args.lost_ack or args.relay_crash or args.recovery:
            from docker_relay_fault import run_fault
            for phase in ('prepare', 'forward'):
                run_fault(runner, phase, TestFailure, crash=args.relay_crash, recover=args.recovery)
                runner.wait_network()
            mode = 'automatic recovery' if args.recovery else 'crash recovery' if args.relay_crash else 'lost-acknowledgment'
            print(f'PASS: relay {mode} tests completed. No key material printed.', flush=True)
            return 0
        print('Restarting node B; other entities remain running...', flush=True)
        restart_needed = True
        if args.crash:
            runner.checked('kill', '-s', 'SIGKILL', 'node-b')
            runner.interrupted_reservation()
        else:
            runner.checked('stop', 'node-b')
        runner.checked('start', 'node-b')
        restart_needed = False
        runner.wait_network()
        time.sleep(5)
        runner.relay()
        mode = 'abrupt failure and reservation quarantine' if args.crash else 'graceful restart'
        print(f'PASS: Docker relay and {mode} checks completed. No key material printed.', flush=True)
        return 0
    except TestFailure as error:
        print('FAIL: '+str(error), file=sys.stderr)
        print('DIAGNOSTIC: '+error.code, file=sys.stderr, flush=True)
        return 1
    finally:
        if restart_needed:
            try:
                runner.checked('start', 'node-b')
                print('Node B start requested during cleanup.', flush=True)
            except TestFailure:
                print('Cleanup failed: start node-b manually.', file=sys.stderr)


if __name__ == '__main__':
    sys.exit(main())
