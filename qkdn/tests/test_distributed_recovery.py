import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from distributed_qkdn.manager.recovery import RecoveryWorker
from distributed_qkdn.manager.relay import RelayController
from distributed_qkdn.node.km.recovery import Recovery
from distributed_qkdn.node.km.store import Store
from distributed_qkdn.node.service import NodeService


def available(store, ident):
    store.begin_round('AB', ident)
    store.ingest('AB', ident, b'x'*32, {})
    store.prepare('AB', ident, store.links['AB'], store.proof(ident))
    store.activate('AB', ident, store.links['AB'])
    with store.db:
        store.db.execute('UPDATE keys SET created=? WHERE id=?', (time.time()-120, ident))


@pytest.fixture
def pair(tmp_path):
    stores = {node: Store(tmp_path/(node+'.db'), node, {'AB': peer}) for node, peer in [('A', 'B'), ('B', 'A')]}
    endpoints = {n: Recovery(s, SimpleNamespace(quarantine=lambda tx: None)) for n, s in stores.items()}
    class Client:
        def __init__(self, node): self.node = node
        def request(self, node, rp, op, payload):
            assert rp == 'recovery'
            return endpoints[node].peer(op, payload)
        def shutdown(self): pass
    service = SimpleNamespace(make_client=Client)
    yield stores, endpoints, RecoveryWorker(service)
    for store in stores.values(): store.close()


def test_asymmetry_quarantines_only_proven_unusable_copies(pair):
    stores, endpoints, worker = pair
    for ident in ('paired', 'missing', 'uncertain', 'consumed', 'reserved', 'young'):
        available(stores['A'], ident)
        if ident != 'missing': available(stores['B'], ident)
    stores['B'].quarantine('uncertain')
    stores['B'].reserve('consumed', 'tx')
    stores['B'].consume('consumed', 'tx')
    stores['B'].reserve('reserved', 'tx')
    stores['B'].quarantine('young')
    with stores['A'].db:
        stores['A'].db.execute('UPDATE keys SET created=? WHERE id=?', (time.time(), 'young'))
    worker.link({'id': 'AB', 'tx': 'A', 'rx': 'B'})
    states = {r['id']: r['state'] for r in stores['A'].db.execute('SELECT id,state FROM keys')}
    assert states == {'paired': 'available', 'missing': 'uncertain', 'uncertain': 'uncertain',
                      'consumed': 'uncertain', 'reserved': 'available', 'young': 'available'}
    assert worker.status()['quarantined'] == 3
    worker.link({'id': 'AB', 'tx': 'A', 'rx': 'B'})
    assert worker.status()['quarantined'] == 3
    assert all('material' not in row for row in endpoints['A'].peer('page', {'link': 'AB', 'after': 0})['rows'])


def test_pagination_does_not_infer_missing_from_peer_page(pair):
    stores, _, worker = pair
    for i in range(140):
        for store in stores.values(): available(store, str(i))
    worker.link({'id': 'AB', 'tx': 'A', 'rx': 'B'})
    worker.link({'id': 'AB', 'tx': 'A', 'rx': 'B'})
    assert worker.status()['quarantined'] == 0
    assert worker.cursors['AB', 'A'] == 0


def test_recent_quarantine_bypasses_large_available_inventory(pair):
    stores, endpoints, worker = pair
    for index in range(140):
        for store in stores.values(): available(store, 'paired-'+str(index))
    for store in stores.values(): available(store, 'beyond-first-page')
    page = endpoints['A'].peer('page', {'link': 'AB', 'after': 0})
    assert 'beyond-first-page' not in {row['id'] for row in page['rows']}
    stores['B'].quarantine('beyond-first-page')
    worker.link({'id': 'AB', 'tx': 'A', 'rx': 'B'})
    assert stores['A']._row('beyond-first-page')['state'] == 'uncertain'
    assert stores['A']._row('paired-0')['state'] == 'available'
    assert worker.status()['quarantined'] == 1


def test_orphan_retirement_preserves_delivered_and_consumed(pair):
    stores, endpoints, _ = pair
    store = stores['A']
    available(store, 'pad')
    store.reserve('pad', 'tx')
    store.consume('pad', 'tx')
    with store.db:
        for ident, state in [('orphan', 'ready'), ('delivered', 'delivered'), ('direct', 'ready')]:
            store.db.execute('INSERT INTO grants VALUES (?,?,?,?,?,?,?,?)',
                (ident, 'alice', 'bob', b'x'*32, time.time()+300, state,
                 'pad' if ident == 'direct' else 'relay:tx', 'tx'))
    assert endpoints['A'].peer('retire_relay', {'tx': 'tx'}) == {'retired': 1}
    assert endpoints['A'].peer('retire_relay', {'tx': 'tx'}) == {'retired': 0}
    rows = {r['id']: (r['state'], r['material']) for r in store.db.execute('SELECT * FROM grants')}
    assert rows['orphan'] == ('uncertain', None)
    assert rows['direct'][0] == 'ready'
    assert rows['delivered'][0] == 'delivered'
    assert store._row('pad')['state'] == 'consumed'


def test_busy_generation_cannot_starve_recent_quarantine(pair):
    stores, _, worker = pair
    for ident in ('target', 'control', 'reserved', 'young'):
        for store in stores.values(): available(store, ident)
    for ident in ('target', 'reserved', 'young'):
        stores['B'].quarantine(ident)
    stores['A'].reserve('reserved', 'in-flight')
    with stores['A'].db:
        stores['A'].db.execute('UPDATE keys SET created=? WHERE id=?', (time.time(), 'young'))
    busy = threading.Lock()
    worker.service.stopped = threading.Event()
    worker.service.config = {'links': [{'id': 'AB', 'tx': 'A', 'rx': 'B'}]}
    worker.service.command_pending = {'AB': threading.Event()}
    worker.service.controller_round_locks = {'AB': busy}
    worker.relays = lambda: True
    busy.acquire()
    try:
        worker.step()
        assert busy.locked()
    finally:
        busy.release()
    assert stores['A']._row('target')['state'] == 'uncertain'
    assert stores['A']._row('control')['state'] == 'available'
    assert stores['A']._row('reserved')['state'] == 'reserved'
    assert stores['A']._row('young')['state'] == 'available'
    assert worker.status()['skipped_links'] == 1
    assert worker.status()['failures'] == 0


def test_peer_failure_does_not_quarantine_local_inventory(pair):
    stores, _, worker = pair
    available(stores['A'], 'isolated')
    original = worker.rpc
    def failing(node, operation, payload):
        if node == 'B': raise ConnectionError('offline')
        return original(node, operation, payload)
    worker.rpc = failing
    with pytest.raises(ConnectionError): worker.link({'id': 'AB', 'tx': 'A', 'rx': 'B'})
    assert stores['A']._row('isolated')['state'] == 'available'


def test_recovery_requires_controller_identity():
    node = SimpleNamespace(controller='controller')
    with pytest.raises(PermissionError):
        NodeService.dispatch(node, 'B', {'rp': 'recovery', 'op': 'page', 'payload': {}})


def test_journal_sweep_only_retires_old_uncertain_transactions(tmp_path):
    directory = tmp_path/'controller/relays'
    directory.mkdir(parents=True)
    for ident, state, age in [('old', 'uncertain', 120), ('new', 'uncertain', 0), ('done', 'done', 120)]:
        path = directory/(ident+'.json')
        path.write_text(json.dumps({'state': state, 'plan': {'tx': ident, 'nodes': ['A', 'B']}}))
        os.utime(path, (time.time()-age, time.time()-age))
    service = SimpleNamespace(stopped=threading.Event(),
        relay=RelayController({'controller': {'id': 'controller'}}, tmp_path, None, {}))
    worker = RecoveryWorker(service)
    calls = []
    def rpc(node, op, payload):
        assert service.relay.lock.acquire(blocking=False)
        service.relay.lock.release()
        calls.append((node, op, payload))
        if node == 'A': raise ConnectionError('offline')
        return {'retired': 1}
    worker.rpc = rpc
    worker.relays()
    assert calls == [('A', 'retire_relay', {'tx': 'old'}), ('B', 'retire_relay', {'tx': 'old'})]
    assert worker.status()['retired_grants'] == 1
    assert worker.status()['failures'] == 1
    assert 'old' in service.relay.pending_recovery


def test_done_history_does_not_delay_recovery_and_completion_survives_restart(tmp_path):
    directory = tmp_path/'controller/relays'
    directory.mkdir(parents=True)
    for index in range(300):
        (directory/(f'a{index:04}.json')).write_text(json.dumps({
            'state': 'done', 'plan': {'tx': f'a{index:04}', 'nodes': ['A', 'B']}}))
    path = directory/'z-pending.json'
    path.write_text(json.dumps({'state': 'uncertain', 'plan': {'tx': 'z-pending', 'nodes': ['A', 'B']}}))
    os.utime(path, (time.time()-120, time.time()-120))
    timestamp = path.stat().st_mtime_ns
    config = {'controller': {'id': 'controller'}}
    controller = RelayController(config, tmp_path, None, {})
    worker = RecoveryWorker(SimpleNamespace(stopped=threading.Event(), relay=controller))
    calls = []
    worker.rpc = lambda node, op, payload: calls.append((node, payload['tx'])) or {'retired': 0}
    assert worker.relays()
    assert calls == [('A', 'z-pending'), ('B', 'z-pending')]
    assert not controller.pending_recovery
    assert json.loads((controller.recovered_directory/'z-pending.json').read_text())['retired'] is True
    assert path.stat().st_mtime_ns == timestamp
    reopened = RelayController(config, tmp_path, None, {})
    assert not reopened.pending_recovery


def test_sweep_health_distinguishes_failure_and_busy_links(tmp_path):
    service = SimpleNamespace(stopped=threading.Event(), config={'links': [{'id': 'AB', 'tx': 'A', 'rx': 'B'}]},
        command_pending={'AB': threading.Event()}, controller_round_locks={'AB': threading.Lock()})
    worker = RecoveryWorker(service)
    worker.link = lambda link: None
    worker.relays = lambda: True
    assert worker.status()['last_sweep'] is None
    worker.step()
    healthy = worker.status()
    assert healthy['state'] == 'healthy'
    assert healthy['last_success'] == healthy['last_sweep']
    service.command_pending['AB'].set()
    worker.step()
    partial = worker.status()
    assert partial['state'] == 'partial'
    assert partial['skipped_links'] == 1
    assert partial['last_success'] == healthy['last_success']
    service.command_pending['AB'].clear()
    def fail(link): raise ConnectionError('offline')
    worker.link = fail
    worker.step()
    failed = worker.status()
    assert failed['state'] == 'checks_failed'
    assert failed['last_sweep_failures'] == 1
    assert failed['last_success'] == healthy['last_success']
    assert failed['sweeps'] == 3


def test_node_restart_resets_both_inventory_cursors():
    reports = {'A': {'boot': 'a1'}, 'B': {'boot': 'b1'}}
    service = SimpleNamespace(stopped=threading.Event(),
        config={'links': [{'id': 'AB', 'tx': 'A', 'rx': 'B'}]},
        report_snapshot=lambda: reports, command_pending={'AB': threading.Event()},
        controller_round_locks={'AB': threading.Lock()})
    worker = RecoveryWorker(service)
    worker.link = lambda link: None
    worker.relays = lambda: True
    worker.step()
    worker.cursors.update({('AB', 'A'): 1000, ('AB', 'B'): 2000})
    worker.step()
    assert worker.cursors['AB', 'A'] == 1000
    reports['B']['boot'] = 'b2'
    worker.step()
    assert ('AB', 'A') not in worker.cursors and ('AB', 'B') not in worker.cursors
