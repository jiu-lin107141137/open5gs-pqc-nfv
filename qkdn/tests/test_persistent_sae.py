from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import os
import sys
import uuid

import pytest

from distributed_qkdn.clients.chat.client import KeyDeliveryError
from distributed_qkdn.clients.chat import persistent


WORKER = '''
import base64, json, uuid
from distributed_qkdn.clients.sae import worker
worker.identity = lambda *args: object()
def request(identity, endpoint, method, target, payload, timing):
    if FAIL:
        raise ConnectionError('simulated ambiguous request')
    ident = str(uuid.uuid4()) if 'enc_keys' in target else payload['key_IDs'][0]['key_ID']
    timing.update(connection_setup_seconds=0, request_response_seconds=0)
    return 200, {'keys': [{'key_ID': ident, 'key': base64.b64encode(b'x'*32).decode()}]}, {
        'version':'TLSv1.3','group':'X25519MLKEM768','peer_signature':'ML-DSA-65','local_signature':'ML-DSA-65'}
worker.request = request
worker.run({'saes':[{'id':'SAE-A','node':'A','peers':['SAE-C']}], 'nodes':[{'id':'A'}]}, 'SAE-A', 'SAE-C')
'''


def provider(monkeypatch, fail=False):
    original = subprocess.Popen
    launches, cleanups = [], []
    def launch(args, **kwargs):
        launches.append(args)
        # The generated Compose override must disable container key logging.
        path = args[args.index('-f', args.index('-f')+1)+1]
        with open(path) as stream:
            assert json.load(stream)['services']['sae-sae-a']['logging']['driver'] == 'none'
        return original([sys.executable, '-u', '-c', 'FAIL='+repr(fail)+'\n'+WORKER], **kwargs)
    monkeypatch.setattr(persistent.subprocess, 'Popen', launch)
    monkeypatch.setattr(persistent.subprocess, 'run', lambda args, **kwargs: cleanups.append(args))
    keys = persistent.PersistentDockerKeys({'compose': '/tmp/compose.json',
        'sae_service': 'sae-sae-a', 'peer_sae': 'SAE-C'})
    return keys, launches, cleanups


def test_persistent_worker_reuses_process_for_concurrent_requests(monkeypatch):
    keys, launches, cleanups = provider(monkeypatch)
    try:
        keys.start()
        keys.start()
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: keys.request('get'), range(12)))
        assert len({ident for ident, key in results}) == 12
        assert all(key == b'x'*32 for ident, key in results)
        ident = results[0][0]
        assert keys.request('retrieve', ident) == (ident, b'x'*32)
        assert len(launches) == 1
    finally:
        keys.close()
    assert keys.process is None and keys.override is None
    assert len(cleanups) == 1
    with pytest.raises(KeyDeliveryError): keys.request('get')
    assert len(launches) == 1


def test_uncertain_worker_request_is_not_restarted_or_resent(monkeypatch):
    keys, launches, cleanups = provider(monkeypatch, fail=True)
    keys.start()
    with pytest.raises(KeyDeliveryError, match='uncertain'): keys.request('get')
    assert keys.broken
    assert keys.process is None
    with pytest.raises(KeyDeliveryError): keys.request('get')
    with pytest.raises(KeyDeliveryError): keys.start()
    assert len(launches) == len(cleanups) == 1
    keys.close()


def test_worker_fault_wrapper_sigkills_after_key_response_without_writing_key(tmp_path):
    from distributed_qkdn.clients.chat.worker_failure import WRAPPER
    marker = tmp_path/'committed.json'
    prelude = '''
import distributed_qkdn.config as config
from distributed_qkdn.clients.sae import worker
config.load = lambda path: {'deployment': {'id': 'SAE-A'}}
worker.request = lambda *args, **kwargs: (200, {'keys': [{'key_ID': 'public-test-id', 'key': 'SECRET'}]}, {})
def run(*args): worker.request()
worker.run = run
PEER = 'SAE-C'
'''
    code = prelude+WRAPPER.replace('/fault/committed.json', str(marker))
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, timeout=10)
    assert result.returncode == -9
    assert json.loads(marker.read_text()) == {'key_id': 'public-test-id', 'response_received': True}
    assert 'SECRET' not in marker.read_text()
    assert result.stdout == b''
