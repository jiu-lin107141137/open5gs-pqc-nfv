#!/usr/bin/env python3
"""Actual SAE HTTPS expiry in the separate, short-lived qkdn-expiry project."""
import argparse
import json
from pathlib import Path
import sys
import time

from test_docker_simulation import Runner, TestFailure, matching_keys


METADATA = '''
import json, sqlite3, sys, time
node, grant = sys.argv[1:]
db = sqlite3.connect('file:/state/'+node+'/km.sqlite3?mode=ro', uri=True)
latest = db.execute("SELECT MAX(expires) FROM keys WHERE state NOT IN ('consumed','expired')").fetchone()[0]
young = db.execute("SELECT COUNT(*) FROM keys WHERE link='AB' AND state='available' AND expires>?", (time.time()+10,)).fetchone()[0]
row = db.execute('SELECT state,expires,material IS NULL FROM grants WHERE id=?', (grant,)).fetchone()
print(json.dumps({'latest_key_expiry': latest, 'young_keys': young, 'grant': list(row) if row else None}))
'''


def validate_project(compose):
    project = json.loads(compose.read_text())
    config = json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    if (project['name'] != 'qkdn-expiry' or not 5 <= config['km']['key_ttl_seconds'] <= 60
            or not config.get('generation', {}).get('enabled', True)
            or {n['id'] for n in config['nodes']} != {'A', 'B'}
            or [(l['id'], l['tx'], l['rx']) for l in config['links']] != [('AB', 'A', 'B')]
            or {s['id']: s['node'] for s in config['saes']} != {'SAE-A': 'A', 'SAE-B': 'B'}):
        raise TestFailure('requires the dedicated short-lifetime qkdn-expiry deployment')
    return config


def manager_record(output, controller):
    # admin.sh status emits one JSON object per deployment, not one JSON document.
    try:
        reports = [json.loads(line) for line in output.splitlines() if line.strip()]
        own = [report for report in reports if report.get('target') == controller]
        if len(own) != 1:
            raise ValueError('missing or duplicate controller status')
        return own[0]['result']['desired_links']['AB']
    except (ValueError, KeyError, TypeError, AttributeError):
        raise TestFailure('manager status parsing failed; expected one controller report in JSON-lines output') from None


def run(runner, config):
    def metadata(node, grant=''):
        result = runner.checked('exec', '-T', 'node-'+node.lower(), '/opt/python/bin/python3',
                                '-c', METADATA, node, grant)
        return json.loads(result.stdout)
    def control(action):
        runner.checked('exec', '-T', 'manager', 'bash', '/bundle/admin.sh',
                       'control-link', '--link-id', 'AB', '--action', action)
    def wait_until(deadline):
        if deadline > time.time()+65:
            raise TestFailure('unexpected long expiry; refusing to wait on a non-test pool')
        while time.time() <= deadline: time.sleep(min(1, max(.01, deadline-time.time())))
    def fresh_ready():
        deadline = time.monotonic()+60
        while True:
            if all(metadata(n)['young_keys'] >= 2 for n in 'AB'): return
            if time.monotonic() >= deadline: raise TestFailure('fresh paired inventory readiness timed out')
            time.sleep(1)
    runner.wait_network()
    response = runner.checked('exec', '-T', 'manager', 'bash', '/bundle/admin.sh', 'status')
    record = manager_record(response.stdout, config['controller']['id'])
    if record['mode'] != 'running' or record['pending'] or record['blocked']:
        raise TestFailure('expiry AB must initially be running with no pending control update')
    restore = False
    try:
        restore = True
        control('pause')
        print('Waiting for pre-existing short-lived test inventory to expire...', flush=True)
        wait_until(time.time()+config['km']['key_ttl_seconds']+1)
        control('resume')
        fresh_ready()
        code, master = runner.sae('sae-sae-a', 'get', '--peer-sae', 'SAE-B', '--number', '2')
        if code or master.get('status') != 200 or len(master['result']['keys']) != 2:
            raise TestFailure('two-key allocation failed; no automatic retry')
        first, expiring = master['result']['keys']
        expiring_id = expiring['key_ID']
        code, slave = runner.sae('sae-sae-b', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', first['key_ID'])
        if code or not matching_keys({'status': 200, 'result': {'keys': [first]}}, slave):
            raise TestFailure('grant retrieval before expiry failed')
        print('PASS: matched key retrieved through PQC HTTPS before expiry', flush=True)
        del first, expiring, master, slave
        control('pause')
        initial = metadata('B', expiring_id)
        if not initial['grant'] or initial['grant'][0] != 'ready':
            raise TestFailure('second grant was not ready before expiry')
        deadline = max(initial['grant'][1], *(metadata(n)['latest_key_expiry'] or 0 for n in 'AB'))
        print('Waiting for grant and remaining test inventory expiry...', flush=True)
        wait_until(deadline+.2)
        code, response = runner.sae('sae-sae-b', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', expiring_id)
        if not code or response.get('status') != 400 or 'keys' in response.get('result', {}):
            raise TestFailure('expired grant was not rejected through HTTPS')
        audit = metadata('B', expiring_id)['grant']
        if not audit or audit[0] != 'expired' or audit[2] != 1:
            raise TestFailure('expired grant material/tombstone audit failed')
        print('PASS: expired grant returned HTTP 400 without keys; stored material cleared', flush=True)
        code, response = runner.sae('sae-sae-a', 'get', '--peer-sae', 'SAE-B')
        if not code or response.get('status') != 503 or 'keys' in response.get('result', {}):
            raise TestFailure('expired pool still allocated a key through HTTPS')
        print('PASS: expired-only pool returned HTTP 503 without keys', flush=True)
        control('resume')
        fresh_ready()
        code, master = runner.sae('sae-sae-a', 'get', '--peer-sae', 'SAE-B')
        if code or master.get('status') != 200: raise TestFailure('fresh allocation after expiry failed')
        ident = master['result']['keys'][0]['key_ID']
        code, slave = runner.sae('sae-sae-b', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', ident)
        if code or not matching_keys(master, slave): raise TestFailure('fresh delivery after expiry failed')
        print('PASS: fresh matched HTTPS delivery works after expiry', flush=True)
    finally:
        if restore: control('resume')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose', type=Path,
        default=Path(__file__).resolve().parents[1]/'dist/qkdn-expiry/compose.json')
    args = parser.parse_args()
    try:
        compose = args.compose.resolve()
        config = validate_project(compose)
        run(Runner(compose, 180), config)
        print('PASS: isolated end-to-end HTTPS expiry checks completed. No keys printed.')
        return 0
    except TestFailure as error:
        print('FAIL: '+str(error), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError):
        print('FAIL: HTTPS expiry test failed; check dedicated project health and AB control state.', file=sys.stderr)
        return 1


if __name__ == '__main__': sys.exit(main())
