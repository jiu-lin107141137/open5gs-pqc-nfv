"""Bounded, explicit B outage test for the supplied A-B-C Docker chat topology."""
import json
from pathlib import Path
import subprocess
import time

from .client import ChatParty, KeyDeliveryError


def check_outage(bundle, timeout=180):
    root = Path(bundle).resolve()
    configs = [json.loads((root/name/'chat.json').read_text()) for name in ('alice', 'bob')]
    compose = Path(configs[0]['compose']).resolve()
    if Path(configs[1]['compose']).resolve() != compose:
        raise ValueError('chat parties must use the same Docker deployment')
    topology = json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    edges = {frozenset((link['tx'], link['rx'])) for link in topology['links']}
    if ({n['id'] for n in topology['nodes']} != {'A', 'B', 'C'}
            or edges != {frozenset(('A', 'B')), frozenset(('B', 'C'))}
            or configs[0]['sae_service'] != 'sae-sae-a' or configs[1]['sae_service'] != 'sae-sae-c'
            or configs[0]['peer_sae'] != 'SAE-C' or configs[1]['peer_sae'] != 'SAE-A'):
        raise ValueError('outage check requires the supplied A-B-C relay topology and SAE pair')
    command = ['docker', 'compose', '-f', str(compose)]

    def docker(*arguments):
        try:
            result = subprocess.run(command+list(arguments), capture_output=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError('Docker outage operation failed or timed out') from None
        if result.returncode:
            raise ValueError('Docker outage operation failed; inspect container status')

    def wait_ready():
        deadline = time.monotonic()+timeout
        while True:
            try:
                for node in ('node-a', 'node-b', 'node-c'):
                    docker('exec', '-T', node, 'bash', '/bundle/check.sh', '--network')
                return
            except ValueError:
                if time.monotonic() >= deadline:
                    raise ValueError('node network readiness deadline exceeded') from None
                time.sleep(2)

    wait_ready()
    received_a, received_b = [], []
    a = ChatParty(root/'alice', received_a.append)
    b = ChatParty(root/'bob', received_b.append)
    restore = False
    try:
        a.start(); b.start()
        a.send('Before relay outage')
        if received_b != ['Before relay outage']:
            raise ValueError('baseline chat failed')
        print('PASS: chat delivery before outage', flush=True)
        restore = True
        docker('stop', 'node-b')
        before = list(received_b)
        try:
            a.send('This message must not reach Bob')
        except KeyDeliveryError:
            pass
        else:
            raise ValueError('message unexpectedly sent while relay B was offline')
        if received_b != before:
            raise ValueError('message reached Bob despite failed key allocation')
        print('PASS: B offline; new key allocation failed and no message reached Bob', flush=True)
        docker('start', 'node-b')
        restore = False
        wait_ready()
        # New user messages, never retries of the failed message.
        a.send('Fresh message after relay recovery')
        b.send('Fresh reply after relay recovery')
        if (received_b != before+['Fresh message after relay recovery']
                or received_a != ['Fresh reply after relay recovery']):
            raise ValueError('unexpected messages after relay recovery')
        print('PASS: fresh bidirectional chat after B recovery; failed message was not retried. No keys printed.', flush=True)
    finally:
        try:
            if restore:
                docker('start', 'node-b')
        finally:
            try:
                a.close()
            finally:
                b.close()
