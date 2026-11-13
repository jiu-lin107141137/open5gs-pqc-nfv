"""Controller route authorization, exact pads, durable failures, and trusted relay."""
import base64
import hashlib
import time
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from types import SimpleNamespace

import pytest
from distributed_qkdn.common.key_size import blocks
from distributed_qkdn.manager.relay import RelayController
from distributed_qkdn.node.km import KeyManager
from distributed_qkdn.node.km.delivery import Delivery, DeliveryError
from distributed_qkdn.node.km.relay import Relay


@pytest.fixture
def network(tmp_path):
    links = [{'id': 'AB', 'tx': 'A', 'rx': 'B'}, {'id': 'BC', 'tx': 'B', 'rx': 'C'}]
    saes = [{'id': 'alice', 'node': 'A', 'peers': ['charlie']}, {'id': 'charlie', 'node': 'C', 'peers': ['alice']}]
    config = {'controller': {'id': 'manager'}, 'links': links, 'saes': saes}
    kms, relays, deliveries, forwarded = {}, {}, {}, []
    controller = None
    faults = {}
    class Client:
        def __init__(self, source, target):
            self.source, self.target = source, target
        def request(self, target, rp, operation, payload):
            if target == 'manager':
                return controller.request(self.source, payload)
            if operation == 'forward':
                forwarded.append((self.source, target, dict(payload)))
            result = relays[target].peer(self.source, operation, payload)
            if faults.get((target, operation)):
                raise ConnectionError('lost acknowledgment')
            return result
        def shutdown(self):
            pass
    for node in 'ABC':
        peers = {l['id']: l['rx'] if node == l['tx'] else l['tx'] for l in links if node in (l['tx'], l['rx'])}
        km = KeyManager(tmp_path/(node+'.db'), node, peers)
        kms[node] = km
        for link, peer in peers.items():
            for i in range(4):
                ident = link+str(i)
                km.store.begin_round(link, ident)
                km.store.ingest(link, ident, hashlib.sha256(ident.encode()).digest(), {})
                km.store.prepare(link, ident, peer, km.store.proof(ident))
                km.store.activate(link, ident, peer)
        factory = lambda target, source=node: Client(source, target)
        deliveries[node] = Delivery(km, node, saes, links, factory)
        relays[node] = Relay(deliveries[node], 'manager', lambda source=node: Client(source, 'manager'))
    controls = {l['id']: SimpleNamespace(record={'mode': 'running', 'pending': None, 'blocked': False}) for l in links}
    controller = RelayController(config, tmp_path, lambda target: Client('manager', target), controls)
    yield controller, kms, relays, deliveries, forwarded, faults, config, Client
    for km in kms.values():
        km.store.close()


def test_matching_keys_and_exact_consumption(network):
    controller, kms, relays, deliveries, forwarded, _, _, _ = network
    result = kms['A'].ksa.get_keys('alice', 'charlie')
    ids = [k['key_ID'] for k in result['keys']]
    assert kms['C'].ksa.retrieve_keys('charlie', 'alice', ids) == result
    assert base64.b64decode(result['keys'][0]['key']) == hashlib.sha256(b'AB0').digest()
    assert kms['A'].store.summary()['AB']['consumed']['count'] == 2
    assert kms['B'].store.summary()['AB']['consumed']['count'] == 2
    assert kms['B'].store.summary()['BC']['consumed']['count'] == 1
    assert kms['C'].store.summary()['BC']['consumed']['count'] == 1
    assert kms['B'].ksa.status()['grants'] == {}
    assert controller.status()['state'] == 'done'
    for caller, target, payload in forwarded:
        assert 'key' not in payload and set(payload) == {'tx', 'ciphertext'}
        assert relays[target].peer(caller, 'forward', payload)['outputs'] == ids
    caller, target, payload = forwarded[-1]
    with pytest.raises(PermissionError):
        relays[target].peer('A', 'forward', payload)
    changed = {**payload, 'ciphertext': base64.b64encode(b'0'*32).decode()}
    with pytest.raises(ValueError):
        relays[target].peer(caller, 'forward', changed)


@pytest.mark.parametrize('size,number',[(128,2),(264,2),(512,2),(4096,16)])
def test_variable_relay_keys_exact_pads_and_maximum_batch(network,size,number):
    controller,kms,relays,_,forwarded,_,_,_=network
    count=(number*size+255)//256
    for node,km in kms.items():
        for link,peer in km.store.links.items():
            for i in range(2*count):
                ident=link+'-extra-'+str(i)
                km.store.begin_round(link,ident)
                km.store.ingest(link,ident,hashlib.sha256(ident.encode()).digest(),{})
                km.store.prepare(link,ident,peer,km.store.proof(ident))
                km.store.activate(link,ident,peer)
    result=kms['A'].ksa.get_keys('alice','charlie',number,size)
    assert len(result['keys'])==number
    assert all(len(base64.b64decode(k['key']))==size//8 for k in result['keys'])
    assert kms['C'].ksa.retrieve_keys('charlie','alice',[k['key_ID'] for k in result['keys']])==result
    for node,link,expected in [('A','AB',(2*number*size+255)//256),('B','AB',(2*number*size+255)//256),('B','BC',count),('C','BC',count)]:
        rows=kms[node].store.db.execute("SELECT material FROM keys WHERE link=? AND state='consumed'",(link,)).fetchall()
        assert len(rows)==expected and all(row['material'] is None for row in rows)
    assert kms['B'].ksa.status()['grants']=={}
    assert all(len(base64.b64decode(p['ciphertext']))==number*size//8 for _,_,p in forwarded)


def test_relay_conserves_fragment_and_pad_bits_across_requests(network):
    _,kms,_,_,_,_,_,_=network
    before={(node,link):km.store.pool_status(link)['available_bits']
            for node,km in kms.items() for link in km.store.links}
    for size in (128,264):
        result=kms['A'].ksa.get_keys('alice','charlie',1,size)
        assert kms['C'].ksa.retrieve_keys('charlie','alice',[result['keys'][0]['key_ID']])==result
    total=128+264
    for (node,link),bits in before.items():
        used=total*(2 if link=='AB' else 1)
        assert kms[node].store.pool_status(link)['available_bits']==bits-used
        assert kms[node].store.db.execute("SELECT sum(bits) FROM keys WHERE link=? AND state='consumed'",(link,)).fetchone()[0]==used
    for link in ('AB','BC'):
        nodes=[node for node,km in kms.items() if link in km.store.links]
        available=[]
        for node in nodes:
            available.append([tuple(row) for row in kms[node].store.db.execute(
                "SELECT id,bits,material FROM keys WHERE link=? AND state='available' ORDER BY id",(link,))])
        assert available[0]==available[1]


def test_reverse_batch(network):
    _, kms, *_ = network
    result = kms['C'].ksa.get_keys('charlie', 'alice', 2)
    assert kms['A'].ksa.retrieve_keys('alice', 'charlie', [k['key_ID'] for k in result['keys']]) == result
    assert kms['C'].store.summary()['BC']['consumed']['count'] == 4
    assert kms['A'].store.summary()['AB']['consumed']['count'] == 2


def test_inventory_filters_near_expiry_before_bounded_page(network):
    controller, kms, relays, *_ = network
    for node, km in kms.items():
        with km.store.db:
            km.store.db.execute('UPDATE keys SET expires=?', (time.time()+3,))
        for link, peer in km.store.links.items():
            for i in range(3):
                ident = 'fresh-'+link+str(i)
                km.store.begin_round(link, ident)
                km.store.ingest(link, ident, hashlib.sha256(ident.encode()).digest(), {})
                km.store.prepare(link, ident, peer, km.store.proof(ident))
                km.store.activate(link, ident, peer)
    assert all(row['id'].startswith('fresh-') for row in relays['A'].inventory('AB'))
    _, _, batches, expires = controller.choose('A', 'C', 1)
    assert all(ident.startswith('fresh-') for batch in batches for ident in batch)
    assert expires > time.time()+30


def test_overlapping_opposite_relays_wait_before_allocating(network):
    controller, kms, *_ = network
    entered, release = threading.Event(), threading.Event()
    original = controller.choose
    calls = []
    def choose(*args):
        calls.append(args)
        if len(calls) == 1:
            entered.set()
            assert release.wait(3)
        return original(*args)
    controller.choose = choose
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(kms['A'].ksa.get_keys, 'alice', 'charlie')
        assert entered.wait(1)
        second = executor.submit(kms['C'].ksa.get_keys, 'charlie', 'alice')
        try:
            with pytest.raises(TimeoutError): second.result(timeout=.05)
        finally:
            release.set()
        assert first.result(timeout=3)['keys']
        assert second.result(timeout=3)['keys']
    assert len(calls) == 2


@pytest.mark.parametrize('full', [False, True])
def test_admission_rejection_has_code_and_starts_no_transaction(network, full):
    controller, kms, *_ = network
    controller.admission_timeout = 0
    if full:
        for _ in range(8): assert controller.admission_slots.acquire(blocking=False)
    else:
        controller.lock.acquire()
    try:
        with pytest.raises(DeliveryError) as error:
            kms['A'].ksa.get_keys('alice', 'charlie')
        assert error.value.code == ('relay_admission_full' if full else 'relay_admission_timeout')
        assert list(controller.directory.glob('*.json')) == []
        assert kms['A'].store.summary()['AB']['available']['count'] == 4
        assert controller.status() is None
    finally:
        if full:
            for _ in range(8): controller.admission_slots.release()
        else:
            controller.lock.release()


@pytest.mark.parametrize('phase', ['prepare', 'forward'])
def test_lost_ack_never_reuses_keys(network, phase):
    controller, kms, relays, _, _, faults, _, _ = network
    faults[('C', phase)] = True
    with pytest.raises(DeliveryError) as error:
        kms['A'].ksa.get_keys('alice', 'charlie')
    assert error.value.status == 503 and controller.status()['state'] == 'uncertain'
    if phase == 'prepare':
        assert kms['A'].store.summary()['AB']['uncertain']['count'] == 2
        assert kms['C'].store.summary()['BC']['uncertain']['count'] == 1
    else:
        assert kms['A'].store.summary()['AB']['consumed']['count'] == 2
        assert kms['C'].ksa.status()['grants']['ready'] == 1
        assert kms['A'].ksa.status()['grants'] == {}

    interrupted = controller.status()['plan']
    states = {}
    for node, km in kms.items():
        for batch in interrupted['ids']:
            for ident in batch:
                row = km.store.db.execute('SELECT state FROM keys WHERE id=?', (ident,)).fetchone()
                if row is None:
                    continue
                states[node, ident] = row['state']
                assert row['state'] in ('uncertain', 'consumed')
                with pytest.raises(ValueError):
                    km.store.reserve(ident, interrupted['tx'])
                with pytest.raises(ValueError):
                    km.store.consume(ident, interrupted['tx'])
    faults.clear()
    fresh = kms['A'].ksa.get_keys('alice', 'charlie')
    ids = [key['key_ID'] for key in fresh['keys']]
    assert not set(ids).intersection(interrupted['outputs'])
    assert kms['C'].ksa.retrieve_keys('charlie', 'alice', ids) == fresh
    for (node, ident), state in states.items():
        assert kms[node].store.db.execute('SELECT state FROM keys WHERE id=?', (ident,)).fetchone()[0] == state


def test_prepared_restart_blocks_forwarding(network, tmp_path):
    controller, kms, relays, deliveries, _, _, config, Client = network
    nodes, links, ids, expires = controller.choose('A', 'C', 1)
    plan = {'tx': 'crash', 'nodes': nodes, 'links': links, 'ids': ids,
            'outputs': ['out'], 'master': 'alice', 'slave': 'charlie', 'expires': expires}
    for node in nodes:
        relays[node].peer('manager', 'prepare', {'plan': plan})
    kms['B'].store.close()
    kms['B'] = KeyManager(tmp_path/'B.db', 'B', {'AB': 'A', 'BC': 'C'})
    deliveries['B'] = Delivery(kms['B'], 'B', config['saes'], config['links'], lambda target: Client('B', target))
    relays['B'] = Relay(deliveries['B'], 'manager', lambda: Client('B', 'manager'))
    assert relays['B'].status()['counts']['uncertain'] == 1
    with pytest.raises(ValueError):
        relays['B'].peer('A', 'forward', {'tx': 'crash', 'ciphertext': base64.b64encode(b'0'*32).decode()})
    assert kms['B'].store.summary()['AB']['uncertain']['count'] == 2


def test_recovery_acknowledges_orphan_that_expired_during_grace(network):
    from distributed_qkdn.manager.recovery import RecoveryWorker
    from distributed_qkdn.node.km.recovery import Recovery
    controller, kms, relays, _, _, faults, *_ = network
    faults['C', 'forward'] = True
    with pytest.raises(DeliveryError): kms['A'].ksa.get_keys('alice', 'charlie')
    plan = controller.status()['plan']
    with kms['C'].store.db:
        kms['C'].store.db.execute('UPDATE grants SET expires=?', (time.time()-1,))
    kms['C'].store.expire()
    controller.pending_recovery[plan['tx']] = (time.time()-61, plan)
    endpoints = {node: Recovery(km.store, relays[node]) for node, km in kms.items()}
    worker = RecoveryWorker(SimpleNamespace(stopped=threading.Event(), relay=controller))
    worker.rpc = lambda node, op, payload: endpoints[node].peer(op, payload)
    worker.relays()
    assert not controller.pending_recovery
    assert (controller.recovered_directory/(plan['tx']+'.json')).is_file()
    row = kms['C'].store.db.execute('SELECT state,material FROM grants').fetchone()
    assert tuple(row) == ('expired', None)


def test_destination_key_expiry_during_forwarding_never_creates_grants(network):
    controller, kms, relays, _, _, _, *_ = network
    original = relays['B'].call
    def expire_then_forward(node, operation, payload):
        if node == 'C' and operation == 'forward':
            with kms['C'].store.db:
                kms['C'].store.db.execute("UPDATE keys SET expires=? WHERE reservation=?",
                    (time.time()-1, payload['tx']))
        return original(node, operation, payload)
    relays['B'].call = expire_then_forward
    with pytest.raises(DeliveryError) as error:
        kms['A'].ksa.get_keys('alice', 'charlie')
    assert error.value.status == 503
    plan = controller.status()['plan']
    # Rejected forward transactions roll back their database changes. Commit the
    # independent expiry maintenance pass, as normal node status heartbeats do.
    kms['C'].store.expire()
    for node, km in kms.items():
        assert km.store.db.execute('SELECT COUNT(*) FROM grants WHERE reservation=?', (plan['tx'],)).fetchone()[0] == 0
        for batch in plan['ids']:
            for ident in batch:
                row = km.store.db.execute('SELECT state,material FROM keys WHERE id=?', (ident,)).fetchone()
                if row is not None:
                    assert tuple(row) == ('expired' if node == 'C' else 'consumed', None)
                    with pytest.raises(ValueError): km.store.reserve(ident, 'new-tx')
                    with pytest.raises(ValueError): km.store.consume(ident, plan['tx'])


@pytest.mark.parametrize('offline',[False,True])
def test_alternate_route_when_depleted(tmp_path,offline):
    links = [{'id': a+b, 'tx': a, 'rx': b} for a, b in [('A','B'),('B','C'),('A','D'),('D','C')]]
    config = {'controller': {'id': 'manager'}, 'links': links}
    class Client:
        def __init__(self, node):
            pass
        def request(self, node, rp, op, payload):
            link = payload['link']
            if offline and node=='B': raise ConnectionError('offline')
            return [] if not offline and link == 'BC' else [{'id': link+str(i), 'expires': time.time()+100} for i in range(4)]
        def shutdown(self):
            pass
    controls = {l['id']: SimpleNamespace(record={'mode': 'running', 'pending': None, 'blocked': False}) for l in links}
    controller = RelayController(config, tmp_path, Client, controls)
    assert controller.choose('A', 'C', 1)[0] == ['A', 'D', 'C']
