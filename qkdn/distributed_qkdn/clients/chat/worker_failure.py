"""Explicit test-only worker replacement; production workers have no fault flags."""
import json
from pathlib import Path
import subprocess
import tempfile

from .client import ChatParty, KeyDeliveryError
from .persistent import PersistentDockerKeys


WRAPPER = r'''
import json, os, signal
from pathlib import Path
from distributed_qkdn.config import load
from distributed_qkdn.clients.sae import worker
original = worker.request
def request(*args, **kwargs):
    response = original(*args, **kwargs)
    if response[0] == 200:
        ident = response[1]['keys'][0]['key_ID']
        with open('/fault/committed.json', 'w') as stream:
            json.dump({'key_id': ident, 'response_received': True}, stream)
            stream.flush(); os.fsync(stream.fileno())
        os.kill(os.getpid(), signal.SIGKILL)
    return response
worker.request = request
config = load('/bundle/deployment.json')
worker.run(config, config['deployment']['id'], PEER)
'''

AUDIT = r'''
import json, sqlite3, sys
node, ident = sys.argv[1:]
db = sqlite3.connect('file:/state/'+node+'/km.sqlite3?mode=ro', uri=True)
row = db.execute('SELECT state,material IS NULL FROM grants WHERE id=?', (ident,)).fetchone()
print(json.dumps(list(row) if row else None))
'''


def check_worker_failure(bundle):
    root = Path(bundle).resolve()
    configs = [json.loads((root/n/'chat.json').read_text()) for n in ('alice', 'bob')]
    if configs[0]['compose'] != configs[1]['compose']:
        raise ValueError('parties must use the same deployment')
    compose = configs[0]['compose']
    topology = json.loads((Path(compose).parent/'bundles/manager-controller/deployment.json').read_text())
    saes = {s['id']: s['node'] for s in topology['saes']}
    def docker(*args):
        try:
            result = subprocess.run(['docker', 'compose', '-f', compose, *args],
                                    capture_output=True, text=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError('worker-failure Docker check failed') from None
        if result.returncode: raise ValueError('worker-failure Docker check rejected')
        return result.stdout

    for phase in ('allocation', 'retrieval'):
        with tempfile.TemporaryDirectory(prefix='qkdn-worker-fault-') as directory:
            config = configs[0 if phase == 'allocation' else 1]
            class FaultKeys(PersistentDockerKeys):
                def _service_override(self):
                    override = super()._service_override()
                    override.update(entrypoint=['/opt/python/bin/python3', '-u', '-c',
                        'PEER='+repr(config['peer_sae'])+'\n'+WRAPPER],
                        environment={'PYTHONPATH': '/bundle/app', 'OPENSSL_CONF': '/bundle/openssl.cnf'},
                        volumes=[directory+':/fault'])
                    return override
            failed = FaultKeys(config)
            received_a, received_b = [], []
            a = ChatParty(root/'alice', received_a.append,
                          failed if phase == 'allocation' else PersistentDockerKeys(configs[0]))
            b = ChatParty(root/'bob', received_b.append,
                          failed if phase == 'retrieval' else PersistentDockerKeys(configs[1]))
            try:
                a.start(); b.start()
                try:
                    a.send('Must not reach the peer after worker failure')
                except (KeyDeliveryError, OSError, RuntimeError, ValueError):
                    pass
                else:
                    raise ValueError('worker failure unexpectedly acknowledged')
                marker = json.loads((Path(directory)/'committed.json').read_text())
                if marker.get('response_received') is not True or not failed.broken:
                    raise ValueError('worker did not fail at the intended boundary')
                if failed.process is not None or failed.override is not None or received_a or received_b:
                    raise ValueError('worker failure cleanup or message receipt mismatch')
                try:
                    failed.request('get')
                except KeyDeliveryError:
                    pass
                else:
                    raise ValueError('broken worker accepted another request')
                try:
                    failed.start()
                except KeyDeliveryError:
                    pass
                else:
                    raise ValueError('broken worker restarted automatically')
                own_sae = configs[1]['peer_sae'] if phase == 'allocation' else configs[0]['peer_sae']
                node = saes[own_sae]
                state = json.loads(docker('exec', '-T', 'node-'+node.lower(),
                    '/opt/python/bin/python3', '-c', AUDIT, node, marker['key_id']))
                if state != ['delivered', 1]:
                    raise ValueError('lost worker response made a delivered grant reusable')
                try:
                    remaining = subprocess.run(['docker', 'ps', '-aq', '--filter',
                        'name=^/'+failed.name+'$'], capture_output=True, text=True, timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    raise ValueError('worker cleanup inspection failed') from None
                if remaining.returncode or remaining.stdout.strip():
                    raise ValueError('failed worker container was not removed')
                print('PASS: worker killed after '+phase+' key receipt; no message, resend or automatic restart; grant stays delivered', flush=True)
            finally:
                try: a.close()
                finally: b.close()
        # Explicit new client sessions, not automatic retry/recovery of the old one.
        received_a, received_b = [], []
        a = ChatParty(root/'alice', received_a.append, PersistentDockerKeys(configs[0]))
        b = ChatParty(root/'bob', received_b.append, PersistentDockerKeys(configs[1]))
        try:
            a.start(); b.start()
            a.send('Fresh session after worker failure')
            b.send('Fresh reply after worker failure')
            if received_a != ['Fresh reply after worker failure'] or received_b != ['Fresh session after worker failure']:
                raise ValueError('fresh worker sessions failed')
            print('PASS: explicit new worker sessions deliver fresh messages in both directions', flush=True)
        finally:
            try: a.close()
            finally: b.close()
    print('PASS: SAE worker failure checks completed. No keys printed.', flush=True)
