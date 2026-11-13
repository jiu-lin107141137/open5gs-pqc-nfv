"""Durable lifecycle invariants, concurrent reservations, and uncertain RPC."""
from concurrent.futures import ThreadPoolExecutor
import os

import pytest

from distributed_qkdn.node.km import KeyManager
from distributed_qkdn.node.km.store import Store
from distributed_qkdn.node.km.kma import KMA


def ingest(store, ident='key', material=b'x'*32):
    store.begin_round('AB', ident)
    store.ingest('AB', ident, material, {'configuration_version': 1})


def available(store, ident='key', peer='B'):
    store.prepare('AB', ident, peer, store.proof(ident))
    store.activate('AB', ident, peer)


def test_ingestion_idempotency_capacity_and_restart(tmp_path):
    path = tmp_path/'km.db'
    s = Store(path, 'A', {'AB': 'B'}, {'capacity_bits': 256})
    ingest(s)
    s.ingest('AB', 'key', b'x'*32, {'configuration_version': 1})
    assert s.summary()['AB']['candidate']['count'] == 1
    with pytest.raises(ValueError):
        s.ingest('AB', 'key', b'y'*32, {})
    with pytest.raises(ValueError, match='full'):
        ingest(s, 'other')
    s.close()
    s = Store(path, 'A', {'AB': 'B'})
    try:
        assert s.summary()['AB']['uncertain']['count'] == 1
        with pytest.raises(ValueError):
            s.begin_round('AB', 'key')
        with pytest.raises(ValueError):
            s.activate('AB', 'key', 'B')
        assert os.stat(path).st_mode & 0o777 == 0o600
    finally:
        s.close()


def test_reserve_consume_persist_and_no_reuse(tmp_path):
    path = tmp_path/'km.db'
    s = Store(path, 'A', {'AB': 'B'})
    ingest(s)
    available(s)
    def reserve(tx):
        try:
            s.reserve('key', tx)
            return tx
        except ValueError:
            return None
    with ThreadPoolExecutor(2) as pool:
        winners = [x for x in pool.map(reserve, ['tx1', 'tx2']) if x]
    assert len(winners) == 1
    assert s.consume('key', winners[0]) == b'x'*32
    with pytest.raises(ValueError):
        s.consume('key', winners[0])
    s.close()
    s = Store(path, 'A', {'AB': 'B'})
    try:
        assert s.summary()['AB']['consumed']['count'] == 1
        assert s.db.execute('SELECT material FROM keys').fetchone()[0] is None
        with pytest.raises(ValueError):
            s.reserve('key', 'new')
        with pytest.raises(ValueError):
            s.activate('AB', 'key', 'B')
    finally:
        s.close()


def test_pending_and_reservations_quarantined_on_recovery(tmp_path):
    path = tmp_path/'km.db'
    s = Store(path, 'A', {'AB': 'B'})
    for ident in ['candidate', 'prepared', 'reserved', 'available']:
        ingest(s, ident)
    s.prepare('AB', 'prepared', 'B', s.proof('prepared'))
    available(s, 'reserved')
    s.reserve('reserved', 'tx')
    available(s, 'available')
    s.close()
    s = Store(path, 'A', {'AB': 'B'})
    try:
        assert s.summary()['AB']['uncertain']['count'] == 3
        assert s.summary()['AB']['available']['count'] == 1
    finally:
        s.close()


def test_expiry_never_releases_reservation(tmp_path):
    now = [100.0]
    s = Store(tmp_path/'km.db', 'A', {'AB': 'B'},
              {'key_ttl_seconds': 10, 'reservation_ttl_seconds': 2}, clock=lambda: now[0])
    try:
        ingest(s)
        available(s)
        s.reserve('key', 'tx')
        now[0] += 3
        assert s.summary()['AB']['uncertain']['count'] == 1
        with pytest.raises(ValueError):
            s.reserve('key', 'another')
        now[0] += 10
        assert s.summary()['AB']['expired']['count'] == 1
        assert s.db.execute('SELECT material FROM keys').fetchone()[0] is None
    finally:
        s.close()


def test_lost_activation_ack_and_peer_binding(tmp_path):
    a = Store(tmp_path/'a.db', 'A', {'AB': 'B'})
    b = Store(tmp_path/'b.db', 'B', {'AB': 'A'})
    class LostAck:
        def request(self, peer, rp, op, payload):
            if op == 'prepare':
                return b.prepare('AB', payload['key_id'], 'A', payload['proof'])
            b.activate('AB', payload['key_id'], 'A')
            raise ConnectionError('lost acknowledgment')
    try:
        ingest(a)
        ingest(b)
        with pytest.raises(ValueError):
            b.prepare('AB', 'key', 'intruder', a.proof('key'))
        assert KMA(a).synchronize('AB', 'key', 'B', LostAck()) == 'uncertain'
        assert a.summary()['AB']['uncertain']['count'] == 1
        assert b.summary()['AB']['available']['count'] == 1
        # A repeated synchronization cannot resurrect the quarantined source.
        assert KMA(a).synchronize('AB', 'key', 'B', LostAck()) == 'uncertain'
    finally:
        a.close()
        b.close()


def test_ksa_grants_are_durable_and_delivered_once(tmp_path):
    path = tmp_path/'km.db'
    km = KeyManager(path, 'A', {'AB': 'B'})
    ingest(km.store)
    available(km.store)
    km.store.reserve('key', 'tx')
    km.ksa.create_grant('grant', 'key', 'tx', 'SAE-A', 'SAE-B')
    km.ksa.create_grant('grant', 'key', 'tx', 'SAE-A', 'SAE-B')
    assert km.store.summary()['AB']['consumed']['count'] == 1
    km.store.close()
    km = KeyManager(path, 'A', {'AB': 'B'})
    try:
        with pytest.raises(ValueError):
            km.ksa.retrieve('grant', 'intruder', 'SAE-B')
        assert km.ksa.retrieve('grant', 'SAE-A', 'SAE-B') == b'x'*32
        with pytest.raises(ValueError):
            km.ksa.retrieve('grant', 'SAE-A', 'SAE-B')
        assert km.ksa.status()['grants']['delivered'] == 1
    finally:
        km.store.close()
    km = KeyManager(path, 'A', {'AB': 'B'})
    try:
        with pytest.raises(ValueError):
            km.ksa.retrieve('grant', 'SAE-A', 'SAE-B')
    finally:
        km.store.close()


def test_exclusive_database_owner(tmp_path):
    path = tmp_path/'km.db'
    s = Store(path, 'A', {'AB': 'B'})
    try:
        with pytest.raises(ValueError, match='already in use'):
            Store(path, 'A', {'AB': 'B'})
    finally:
        s.close()


def test_abrupt_exit_recovers_committed_states(tmp_path):
    import subprocess
    import sys
    path = tmp_path/'crashed.db'
    script = '''
import os, sys
from distributed_qkdn.node.km.store import Store
s = Store(sys.argv[1], 'A', {'AB': 'B'})
for ident in ('pending', 'spent'):
    s.begin_round('AB', ident)
    s.ingest('AB', ident, b'x'*32, {})
s.prepare('AB', 'spent', 'B', s.proof('spent'))
s.activate('AB', 'spent', 'B')
s.reserve('spent', 'tx')
s.consume('spent', 'tx')
os._exit(0)
'''
    subprocess.run([sys.executable, '-c', script, str(path)], check=True, timeout=10)
    s = Store(path, 'A', {'AB': 'B'})
    try:
        states = s.summary()['AB']
        assert states['consumed']['count'] == 1
        assert states['uncertain']['count'] == 1
        with pytest.raises(ValueError):
            s.reserve('spent', 'new')
    finally:
        s.close()
