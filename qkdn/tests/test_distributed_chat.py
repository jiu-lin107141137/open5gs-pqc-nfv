import base64
import json
import os
from pathlib import Path
import socket
import sqlite3
import threading
import uuid
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from distributed_qkdn.clients.chat.client import ChatParty, DockerKeys, aad


def test_authenticated_message_and_durable_duplicate_rejection(tmp_path):
    path = tmp_path/'chat.db'
    received, calls = [], []
    key = b'x'*32
    ident = str(uuid.uuid4())
    party = ChatParty.__new__(ChatParty)
    party.name, party.peer = 'bob', 'alice'
    party.profile = lambda name, seconds: None
    party.lock = threading.Lock()
    party.db = sqlite3.connect(path)
    party.db.execute('CREATE TABLE used (direction TEXT, key_id TEXT, PRIMARY KEY(direction,key_id))')
    def request(op, key_id):
        calls.append((op, key_id))
        return key_id, key
    party.keys = SimpleNamespace(request=request)
    party.notify = received.append
    def message():
        m = {'id': str(uuid.uuid4()), 'sender': 'alice', 'receiver': 'bob', 'key_ID': ident}
        nonce = b'n'*12
        m['nonce'] = base64.b64encode(nonce).decode()
        m['ciphertext'] = base64.b64encode(AESGCM(key).encrypt(nonce, b'hello', aad(m))).decode()
        return m
    m = message()
    envelope = {'dst': 'bob', 'rp': 'chat', 'op': 'message', 'payload': m}
    assert party.receive('alice', envelope) == {'received': m['id']}
    assert received == ['hello']
    party.db.close()
    party.db = sqlite3.connect(path)
    with pytest.raises(ValueError, match='already used'): party.receive('alice', envelope)
    assert len(calls) == 1
    with pytest.raises(PermissionError): party.receive('mallory', envelope)
    # Changing authenticated metadata invalidates the tag. Even failed messages
    # cannot consume or retry the same key ID a second time.
    ident = str(uuid.uuid4())
    m = message()
    m['id'] = str(uuid.uuid4())
    with pytest.raises(ValueError, match='authentication failed'):
        party.receive('alice', {**envelope, 'payload': m})
    assert received == ['hello']
    with pytest.raises(ValueError, match='already used'):
        party.receive('alice', {**envelope, 'payload': m})
    party.db.close()


def test_docker_key_failure_never_retries_or_exposes_response(monkeypatch):
    calls = []
    def run(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1, stdout='private failure content')
    monkeypatch.setattr('distributed_qkdn.clients.chat.client.subprocess.run', run)
    provider = DockerKeys({'compose': '/tmp/compose.json', 'sae_service': 'sae-sae-a', 'peer_sae': 'SAE-C'})
    with pytest.raises(ValueError, match='no automatic retry') as error:
        provider.request('get')
    assert 'private' not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize('code,expected', [('relay_admission_timeout', 'relay_admission_timeout'),
                                        ('private exception text', 'key_service_rejected')])
def test_key_failure_codes_are_allowlisted(monkeypatch, code, expected):
    from distributed_qkdn.clients.chat.client import KeyDeliveryError
    response = {'status': 503, 'result': {'code': code, 'message': 'private message'},
        'tls': {'version': 'TLSv1.3', 'group': 'X25519MLKEM768',
                'peer_signature': 'ML-DSA-65', 'local_signature': 'ML-DSA-65'}}
    monkeypatch.setattr('distributed_qkdn.clients.chat.client.subprocess.run',
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=json.dumps(response)))
    provider = DockerKeys({'compose': '/tmp/compose.json', 'sae_service': 'sae-sae-a', 'peer_sae': 'SAE-C'})
    with pytest.raises(KeyDeliveryError) as error: provider.request('get')
    assert error.value.code == expected
    assert 'private' not in str(error.value)


@pytest.mark.parametrize('timing', [None, {'identity_seconds': .2, 'https_request_seconds': .5},
                                  {'identity_seconds': -1, 'https_request_seconds': 99}])
def test_docker_timing_residual_is_validated_and_contains_no_keys(monkeypatch, timing):
    ident = str(uuid.uuid4())
    response = {'status': 200, 'result': {'keys': [{'key_ID': ident,
        'key': base64.b64encode(b'x'*32).decode()}]},
        'timing': timing, 'tls': {'version': 'TLSv1.3', 'group': 'X25519MLKEM768',
        'peer_signature': 'ML-DSA-65', 'local_signature': 'ML-DSA-65'}}
    monkeypatch.setattr('distributed_qkdn.clients.chat.client.subprocess.run',
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=json.dumps(response)))
    clock = iter([10, 12])
    monkeypatch.setattr('distributed_qkdn.clients.chat.client.time.perf_counter', lambda: next(clock))
    events = {}
    provider = DockerKeys({'compose': '/tmp/compose.json', 'sae_service': 'sae-sae-a', 'peer_sae': 'SAE-C'})
    provider.profile = lambda name, seconds: events.update({name: seconds})
    assert provider.request('get') == (ident, b'x'*32)
    assert events['docker_get_command'] == 2
    if timing and timing['identity_seconds'] >= 0:
        assert events['docker_get_residual'] == pytest.approx(1.3)
        assert events['sae_get_https'] == .5
    else:
        assert events == {'docker_get_command': 2}
    assert ident not in json.dumps(events)


def test_key_delivery_profile_uses_only_successful_request_response_timing(monkeypatch):
    provider = DockerKeys({'compose': '/tmp/compose.json', 'sae_service': 'sae-sae-a', 'peer_sae': 'SAE-C'})
    events = []
    provider.profile = lambda name, seconds: events.append((name, seconds))
    response = {'status': 200, 'result': {'keys': [{'key_ID': str(uuid.uuid4()),
        'key': base64.b64encode(b'x'*32).decode()}]},
        'tls': {'version': 'TLSv1.3', 'group': 'X25519MLKEM768',
                'peer_signature': 'ML-DSA-65', 'local_signature': 'ML-DSA-65'},
        'timing': {'request_response_seconds': 0, 'connection_setup_seconds': 0}}
    monkeypatch.setattr('distributed_qkdn.clients.chat.client.subprocess.run',
        lambda *args, **kwargs: SimpleNamespace(returncode=0 if response['status']==200 else 1, stdout=json.dumps(response)))
    provider.request('get')
    assert ('sae_get_key_delivery', 0) in events
    events.clear()
    response.update(status=503, result={'code': 'relay_admission_timeout'})
    from distributed_qkdn.clients.chat.client import KeyDeliveryError
    with pytest.raises(KeyDeliveryError): provider.request('get')
    assert ('sae_get_request_response', 0) in events
    assert not any(name.endswith('_key_delivery') for name, seconds in events)


def test_ctrl_c_closes_party_without_traceback(monkeypatch, capsys):
    from distributed_qkdn.clients.chat.__main__ import main
    calls = []
    class Party:
        def __init__(self, *args): pass
        def start(self): calls.append('started')
        def close(self): calls.append('closed')
    monkeypatch.setattr('distributed_qkdn.clients.chat.client.ChatParty', Party)
    monkeypatch.setattr('sys.argv', ['chat', 'run', '--bundle', '/unused'])
    def interrupt(*args): raise KeyboardInterrupt
    monkeypatch.setattr('builtins.input', interrupt)
    previous = os.umask(0o077)
    try:
        main()
    finally:
        os.umask(previous)
    assert calls == ['started', 'closed']
    output = capsys.readouterr()
    assert 'Chat stopped.' in output.out
    assert output.err == ''


@pytest.mark.parametrize('interrupt', [False, True])
def test_chat_outage_checks_failure_and_restores_b(tmp_path, monkeypatch, interrupt):
    from distributed_qkdn.clients.chat import outage
    from distributed_qkdn.clients.chat.client import KeyDeliveryError
    deployment = tmp_path/'deployment'
    (deployment/'bundles/manager-controller').mkdir(parents=True)
    compose = deployment/'compose.json'
    compose.write_text('{}')
    (deployment/'bundles/manager-controller/deployment.json').write_text(json.dumps({
        'nodes': [{'id': n} for n in 'ABC'],
        'links': [{'tx': 'A', 'rx': 'B'}, {'tx': 'B', 'rx': 'C'}]}))
    root = tmp_path/'chat'
    for name, own, peer in [('alice', 'a', 'C'), ('bob', 'c', 'A')]:
        (root/name).mkdir(parents=True)
        (root/name/'chat.json').write_text(json.dumps({
            'compose': str(compose), 'sae_service': 'sae-sae-'+own, 'peer_sae': 'SAE-'+peer}))
    state = {'online': True}
    operations, messages, parties = [], [], {}
    def docker(args, **kwargs):
        operation = args[4:]
        operations.append(operation)
        if operation == ['stop', 'node-b']: state['online'] = False
        if operation == ['start', 'node-b']: state['online'] = True
        return SimpleNamespace(returncode=0)
    class Party:
        def __init__(self, path, notify):
            self.name, self.notify, self.closed = path.name, notify, False
            parties[self.name] = self
        def start(self): pass
        def send(self, message):
            messages.append(message)
            if not state['online']:
                if interrupt: raise KeyboardInterrupt
                raise KeyDeliveryError('offline')
            parties['bob' if self.name == 'alice' else 'alice'].notify(message)
        def close(self): self.closed = True
    monkeypatch.setattr(outage, 'ChatParty', Party)
    monkeypatch.setattr(outage.subprocess, 'run', docker)
    if interrupt:
        with pytest.raises(KeyboardInterrupt): outage.check_outage(root)
    else:
        outage.check_outage(root)
        assert messages == ['Before relay outage', 'This message must not reach Bob',
                            'Fresh message after relay recovery', 'Fresh reply after relay recovery']
    assert operations.count(['stop', 'node-b']) == operations.count(['start', 'node-b']) == 1
    assert state['online'] and all(p.closed for p in parties.values())


@pytest.mark.skipif(os.environ.get('QKDN_DISTRIBUTED_INTEGRATION') != '1', reason='real PQC sockets')
def test_pqc_chat_socket_roundtrip(tmp_path, monkeypatch):
    from distributed_qkdn.clients.chat.__main__ import prepare
    deployment = tmp_path/'deployment'
    (deployment/'bundles/manager-controller').mkdir(parents=True)
    (deployment/'compose.json').write_text('{}')
    (deployment/'bundles/manager-controller/deployment.json').write_text(json.dumps({
        'saes': [{'id': 'SAE-A', 'peers': ['SAE-C']}, {'id': 'SAE-C', 'peers': ['SAE-A']}]}))
    root = prepare(deployment/'compose.json', tmp_path/'chat')
    endpoints = []
    held = []
    try:
        for i in range(4):
            s = socket.socket(); s.bind(('127.0.0.1', 0)); held.append(s)
        for index, name in enumerate(('alice', 'bob')):
            config = json.loads((root/name/'chat.json').read_text())
            config['own'].update(port=held[index*2].getsockname()[1], backend_port=held[index*2+1].getsockname()[1])
            endpoints.append(config['own'])
        for index, name in enumerate(('alice', 'bob')):
            path = root/name/'chat.json'
            config = json.loads(path.read_text()); config.update(own=endpoints[index], peer=endpoints[1-index])
            path.write_text(json.dumps(config))
    finally:
        for s in held: s.close()
    pool = {}
    class Keys:
        def request(self, operation, ident=None):
            if operation == 'get':
                ident = str(uuid.uuid4()); pool[ident] = os.urandom(32)
                return ident, pool[ident]
            return ident, pool.pop(ident)
    received_a, received_b = [], []
    a = ChatParty(root/'alice', received_a.append, Keys())
    b = ChatParty(root/'bob', received_b.append, Keys())
    try:
        a.start(); b.start()
        evidence = a.send('hello from A')
        b.send('hello from B')
        assert evidence['group'] == 'X25519MLKEM768'
        assert evidence['peer_signature'] == 'ML-DSA-65'
        assert received_a == ['hello from B'] and received_b == ['hello from A']
        assert pool == {}
    finally:
        a.close(); b.close()
    from distributed_qkdn.clients.chat import load
    monkeypatch.setattr(load, 'ChatParty', lambda path, notify: ChatParty(path, notify, Keys()))
    report = load.run_load(root, messages=4, concurrency=2)
    assert report['acknowledged'] == report['received_unique'] == 4
    assert report['failed_or_uncertain'] == 0
    assert report['confirmed_application_keys'] == 4
    assert report['phase_latency']['sender_peer_delivery_and_ack']['count'] == 4
    assert report['phase_latency']['receiver_decrypt']['count'] == 4
