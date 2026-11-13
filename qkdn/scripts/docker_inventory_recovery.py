"""Deterministic asymmetric-inventory test using existing paired simulation keys."""
import json
import time


CANDIDATES = r'''
import json, sqlite3, sys, time
node = sys.argv[1]
db = sqlite3.connect('file:/state/'+node+'/km.sqlite3?mode=ro', uri=True)
rows = db.execute("SELECT id FROM keys WHERE link='AB' AND state='available' "
                  "AND created<? AND expires>? ORDER BY created DESC,id DESC LIMIT 128",
                  (time.time()-70, time.time()+300))
print(json.dumps([r[0] for r in rows]))
'''

INJECT = r'''
import json, sys, time
from pathlib import Path
from distributed_qkdn.node.km.store import Store
config = json.loads(Path('/bundle/deployment.json').read_text())
links = {l['id']: l['rx'] if l['tx']=='B' else l['tx']
         for l in config['links'] if 'B' in (l['tx'], l['rx'])}
s = Store('/state/B/km.sqlite3', 'B', links, config.get('km'))
ident = sys.argv[1]
row = s.db.execute('SELECT link,state,created,expires FROM keys WHERE id=?', (ident,)).fetchone()
assert row and row['link']=='AB' and row['state']=='available'
assert row['created'] < time.time()-60 and row['expires'] > time.time()+240
s.quarantine(ident)
s.close()
print('injected')
'''

STATES = r'''
import json, sqlite3, sys
node, target, control = sys.argv[1:]
db = sqlite3.connect('file:/state/'+node+'/km.sqlite3?mode=ro', uri=True)
result = {}
for name, ident in [('target', target), ('control', control)]:
    row = db.execute('SELECT state FROM keys WHERE id=?', (ident,)).fetchone()
    result[name] = row[0] if row else 'missing'
print(json.dumps(result))
'''


def run_inventory(runner, failure):
    def read(service, code, *arguments):
        result = runner.checked('exec', '-T', service, '/opt/python/bin/python3', '-c', code, *arguments)
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise failure('Inventory check did not return valid metadata.') from None

    print('Waiting for two matched AB keys older than 70 seconds with sufficient lifetime...', flush=True)
    deadline = time.monotonic()+runner.timeout
    while True:
        a = read('node-a', CANDIDATES, 'A')
        b = set(read('node-b', CANDIDATES, 'B'))
        paired = [ident for ident in a if ident in b]
        if len(paired) >= 2:
            target, control = paired[:2]
            break
        if time.monotonic() >= deadline:
            raise failure('No suitable paired AB keys; verify generation, TTL, and available inventory.')
        time.sleep(5)
    restart_needed = True
    try:
        runner.checked('stop', 'node-b')
        runner.checked('run', '--rm', '--no-deps', '-T', '-e', 'PYTHONPATH=/bundle/app',
                       '--entrypoint', '/opt/python/bin/python3', 'node-b', '-c', INJECT, target)
        # A must not have been altered by the local injection or by peer downtime.
        if read('node-a', STATES, 'A', target, control) != {'target': 'available', 'control': 'available'}:
            raise failure('Unexpected A inventory before peer restart; avoid concurrent SAE allocations.')
        runner.checked('start', 'node-b')
        restart_needed = False
        runner.wait_network()
        print('PASS: B target quarantined; A initially available; waiting for controller reconciliation...', flush=True)
        deadline = time.monotonic()+runner.timeout
        while True:
            a = read('node-a', STATES, 'A', target, control)
            b = read('node-b', STATES, 'B', target, control)
            if a['control'] != 'available' or b['control'] != 'available':
                raise failure('Healthy control key changed; avoid concurrent SAE allocations.')
            if a['target'] == b['target'] == 'uncertain':
                break
            if a['target'] != 'available' or b['target'] != 'uncertain':
                raise failure('Unexpected asymmetric target lifecycle state.')
            if time.monotonic() >= deadline:
                raise failure('Inventory recovery deadline exceeded; inspect controller sweep health and deployed recovery sources.')
            time.sleep(5)
        print('PASS: controller quarantined asymmetric A copy; healthy paired control stayed available', flush=True)
        runner.relay()
        for node in 'AB':
            if read('node-'+node.lower(), STATES, node, target, control)['target'] != 'uncertain':
                raise failure('Quarantined target changed after fresh relay.')
        print('PASS: fresh relay works and asymmetric copies remain unavailable. No key material printed.', flush=True)
    finally:
        if restart_needed:
            runner.checked('start', 'node-b')
