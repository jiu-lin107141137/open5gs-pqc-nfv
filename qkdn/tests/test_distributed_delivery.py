"""Direct delivery transactions, batch atomicity, replay, and SAE authorization."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from distributed_qkdn.node.km.delivery import Delivery, DeliveryError
from distributed_qkdn.node.interfaces.etsi014 import ETSIServer
from distributed_qkdn.node.km import KeyManager
from distributed_qkdn.node.km.recovery import Recovery
from distributed_qkdn.manager.recovery import RecoveryWorker
from types import SimpleNamespace
import threading

SAES = [{'id': 'alice', 'node': 'A', 'peers': ['bob']},
        {'id': 'bob', 'node': 'B', 'peers': ['alice']}]
LINKS = [{'id': 'AB', 'tx': 'A', 'rx': 'B'}]


@pytest.fixture
def pair(tmp_path):
    km_a = KeyManager(tmp_path/'a.db', 'A', {'AB': 'B'})
    km_b = KeyManager(tmp_path/'b.db', 'B', {'AB': 'A'})
    deliveries = {}
    class Client:
        def __init__(self, source, target):
            self.source, self.target = source, target
        def request(self, destination, rp, operation, payload):
            return deliveries[self.target].peer(self.source, operation, payload)
        def shutdown(self):
            pass
    deliveries['A'] = Delivery(km_a, 'A', SAES, LINKS, lambda target: Client('A', target))
    deliveries['B'] = Delivery(km_b, 'B', SAES, LINKS, lambda target: Client('B', target))
    for km, peer in [(km_a, 'B'), (km_b, 'A')]:
        for ident in ('one', 'two'):
            km.store.begin_round('AB', ident)
            km.store.ingest('AB', ident, (b'x' if ident == 'one' else b'y')*32, {})
            km.store.prepare('AB', ident, peer, km.store.proof(ident))
            km.store.activate('AB', ident, peer)
    yield deliveries, km_a, km_b
    km_a.store.close()
    km_b.store.close()


def test_batch_matching_once_and_no_secret_in_journal(pair):
    ds, a, b = pair
    result = a.ksa.get_keys('alice', 'bob', 2)
    ids = [k['key_ID'] for k in result['keys']]
    assert b.ksa.retrieve_keys('bob', 'alice', ids) == result
    with pytest.raises(DeliveryError):
        b.ksa.retrieve_keys('bob', 'alice', ids)
    assert a.store.summary()['AB']['consumed']['count'] == 2
    assert b.store.summary()['AB']['consumed']['count'] == 2
    assert a.ksa.status()['delivery_enabled']
    assert 'eHh4' not in a.store.db.execute('SELECT plan FROM deliveries').fetchone()[0]


def test_direct_allocation_skips_nearly_expired_oldest_key(pair):
    _, a, b = pair
    import time
    for km in (a, b):
        with km.store.db:
            km.store.db.execute("UPDATE keys SET expires=? WHERE id='one'", (time.time()+2,))
    result = a.ksa.get_keys('alice', 'bob')
    row = a.store.db.execute('SELECT source_key FROM grants WHERE id=?', (result['keys'][0]['key_ID'],)).fetchone()
    assert row['source_key'] == 'two'
    assert b.ksa.retrieve_keys('bob', 'alice', [result['keys'][0]['key_ID']]) == result


def test_authorization_and_request_validation(pair):
    ds, a, b = pair
    for caller, other in [('intruder', 'bob'), ('bob', 'alice'), ('alice', 'unknown')]:
        with pytest.raises(DeliveryError) as error:
            a.ksa.get_keys(caller, other)
        assert error.value.status == 401
    for number, size in [(0, 256), (True, 256), (17, 256), (1, 120)]:
        with pytest.raises(DeliveryError):
            a.ksa.get_keys('alice', 'bob', number, size)
    assert a.store.summary()['AB']['available']['count'] == 2


def test_lost_commit_ack_is_conservative_and_replay_idempotent(pair):
    ds, a, b = pair
    real = ds['A'].client_factory
    saved = {}
    class LostAck:
        def request(self, destination, rp, operation, payload):
            saved['plan'] = payload['plan']
            result = ds['B'].peer('A', operation, payload)
            if operation == 'commit':
                raise ConnectionError('ack lost')
            return result
        def shutdown(self):
            pass
    ds['A'].client_factory = lambda _: LostAck()
    with pytest.raises(DeliveryError) as error:
        a.ksa.get_keys('alice', 'bob')
    assert error.value.status == 503
    assert a.store.summary()['AB']['uncertain']['count'] == 1
    assert b.store.summary()['AB']['consumed']['count'] == 1
    plan = saved['plan']
    assert ds['B'].peer('A', 'commit', {'plan': plan})['committed']
    conflicting = {**plan, 'outputs': ['different']}
    with pytest.raises(ValueError):
        ds['B'].peer('A', 'commit', {'plan': conflicting})
    with pytest.raises(PermissionError):
        ds['B'].peer('intruder', 'commit', {'plan': plan})


def test_partial_batch_reservation_rolls_back(pair):
    ds, a, b = pair
    b.store.reserve('two', 'another')
    with pytest.raises(DeliveryError):
        a.ksa.get_keys('alice', 'bob', 2)
    assert a.store.summary()['AB']['uncertain']['count'] == 2
    assert b.store.summary()['AB']['available']['count'] == 1
    assert b.store.db.execute('SELECT COUNT(*) FROM grants').fetchone()[0] == 0


@pytest.mark.parametrize('phase', ['prepare', 'commit'])
def test_automatic_direct_recovery_retires_orphans_and_blocks_replay(pair, phase):
    ds, a, b = pair
    saved = {}
    class LostAck:
        def request(self, destination, rp, operation, payload):
            saved['plan'] = payload['plan']
            result = ds['B'].peer('A', operation, payload)
            if operation == phase: raise ConnectionError('lost acknowledgment')
            return result
        def shutdown(self): pass
    ds['A'].client_factory = lambda _: LostAck()
    with pytest.raises(DeliveryError): a.ksa.get_keys('alice', 'bob')
    endpoints = {node: Recovery(km.store, None) for node, km in [('A', a), ('B', b)]}
    assert endpoints['A'].peer('direct_page', {'after': 0})['rows'] == []
    with a.store.db:
        a.store.db.execute('UPDATE delivery_recovery SET first_seen=first_seen-61')
    page = endpoints['A'].peer('direct_page', {'after': 0})
    assert page['rows'][0]['plan'] == saved['plan']
    service = SimpleNamespace(stopped=threading.Event(), config={'nodes': [{'id': 'A'}, {'id': 'B'}]})
    worker = RecoveryWorker(service)
    worker.rpc = lambda node, op, payload: endpoints[node].peer(op, payload)
    worker.direct_deliveries()
    plan = saved['plan']
    for node, km in [('A', a), ('B', b)]:
        assert endpoints[node].peer('direct_state', {'plan': plan})['state'] == 'uncertain'
        assert km.store._row(plan['ids'][0])['state'] == ('consumed' if node == 'B' and phase == 'commit' else 'uncertain')
    with pytest.raises(DeliveryError): b.ksa.retrieve_keys('bob', 'alice', plan['outputs'])
    if phase == 'commit':
        row = b.store.db.execute('SELECT state,material FROM grants WHERE id=?', (plan['outputs'][0],)).fetchone()
        assert tuple(row) == ('uncertain', None)
    with pytest.raises(ValueError): ds['B'].peer('A', 'commit', {'plan': plan})
    with pytest.raises(ValueError): endpoints['B'].peer('retire_direct', {'plan': {**plan, 'outputs': ['conflict']}})
    worker.direct_deliveries()
    assert worker.status()['retired_grants'] == (1 if phase == 'commit' else 0)
    class HealthyPeer:
        def request(self, destination, rp, operation, payload):
            return ds['B'].peer('A', operation, payload)
        def shutdown(self): pass
    ds['A'].client_factory = lambda _: HealthyPeer()
    fresh = a.ksa.get_keys('alice', 'bob')
    assert b.ksa.retrieve_keys('bob', 'alice', [k['key_ID'] for k in fresh['keys']]) == fresh


def test_successful_direct_delivery_is_not_retired(pair):
    _, a, b = pair
    result = a.ksa.get_keys('alice', 'bob')
    endpoints = {node: Recovery(km.store, None) for node, km in [('A', a), ('B', b)]}
    for endpoint in endpoints.values():
        assert endpoint.peer('direct_page', {'after': 0})['rows'] == []
    plan = json.loads(a.store.db.execute('SELECT plan FROM deliveries').fetchone()[0])
    with pytest.raises(ValueError): endpoints['A'].peer('retire_direct', {'plan': plan})
    assert b.ksa.retrieve_keys('bob', 'alice', [result['keys'][0]['key_ID']]) == result


def test_http_dispatch_and_invalid_fields(pair):
    _, a, b = pair
    server = ETSIServer(None, a.ksa)
    route = '/api/v1/keys/bob/'
    assert server.dispatch('alice', 'GET', route+'status', b'')['stored_key_count'] == 2
    for body in [b'{"number":1,"number":2}', b'{"number":NaN}', b'{"size":120}', b'{"additional_slave_SAE_IDs":["other"]}']:
        with pytest.raises(ValueError):
            server.dispatch('alice', 'POST', route+'enc_keys', body)
    result = server.dispatch('alice', 'GET', route+'enc_keys?number=1&size=256', b'')
    ident = result['keys'][0]['key_ID']
    other = ETSIServer(None, b.ksa)
    assert other.dispatch('bob', 'POST', '/api/v1/keys/alice/dec_keys', json.dumps({'key_IDs': [{'key_ID': ident}]}).encode()) == result


def test_etsi_extensions_defaults_and_atomic_missing_batch(pair):
    import uuid
    _, a, b = pair
    server=ETSIServer(None,a.ksa)
    route='/api/v1/keys/bob/enc_keys'
    for body in [b'{"extension_optional":[1]}',b'{"extension_mandatory":[null]}',
                 b'{"additional_slave_SAE_IDs":[1]}',b'{"size":257}']:
        with pytest.raises(ValueError):server.dispatch('alice','POST',route,body)
    with pytest.raises(DeliveryError,match='not all extension_mandatory parameters are supported'):
        server.dispatch('alice','POST',route,b'{"extension_mandatory":[{"vendor_x":true}]}')
    result=server.dispatch('alice','POST',route,b'{"number":2,"extension_optional":[{"vendor_x":{"anything":true}}]}')
    ids=[k['key_ID'] for k in result['keys']]
    receiver=ETSIServer(None,b.ksa)
    target='/api/v1/keys/alice/dec_keys'
    with pytest.raises(DeliveryError) as error:
        receiver.dispatch('bob','POST',target,json.dumps({'key_IDs':[{'key_ID':ids[0]},{'key_ID':str(uuid.uuid4())}]}).encode())
    assert error.value.status==400
    assert b.store.db.execute("SELECT count(*) FROM grants WHERE state='ready'").fetchone()[0]==2
    request={'key_IDs':[{'key_ID':i,'key_ID_extension':{}} for i in ids],'key_IDs_extension':{}}
    assert receiver.dispatch('bob','POST',target,json.dumps(request).encode())==result
    with pytest.raises(DeliveryError) as error:
        receiver.dispatch('bob','GET',target+'?key_ID='+ids[0],b'')
    assert error.value.status==400


@pytest.mark.parametrize('suffix', ['?number=+1','?number=1&number=1','?size=256.0','?extension_optional='])
def test_invalid_get_never_consumes_keys(pair,suffix):
    _,a,_=pair
    with pytest.raises(ValueError):
        ETSIServer(None,a.ksa).dispatch('alice','GET','/api/v1/keys/bob/enc_keys'+suffix,b'')
    assert a.store.summary()['AB']['available']['count']==2


def test_invalid_uuid_and_wrong_pair_are_distinct(pair):
    _,a,b=pair
    receiver=ETSIServer(None,b.ksa)
    with pytest.raises(ValueError):
        receiver.dispatch('bob','GET','/api/v1/keys/alice/dec_keys?key_ID=invalid',b'')
    result=a.ksa.get_keys('alice','bob')
    ident=result['keys'][0]['key_ID']
    with b.store.db:
        b.store.db.execute("UPDATE grants SET master='other' WHERE id=?",(ident,))
    with pytest.raises(DeliveryError) as error:b.ksa.retrieve_keys('bob','alice',[ident])
    assert error.value.status==401


@pytest.mark.parametrize('size,number',[(128,2),(264,1),(512,1),(4096,16)])
def test_variable_direct_keys_whole_block_consumption(pair,size,number):
    import base64
    import hashlib
    from distributed_qkdn.common.key_size import blocks
    _,a,b=pair
    count=(size*number+255)//256
    for km,peer in [(a,'B'),(b,'A')]:
        for i in range(count):
            ident='extra-'+str(i)
            km.store.begin_round('AB',ident)
            km.store.ingest('AB',ident,hashlib.sha256(ident.encode()).digest(),{})
            km.store.prepare('AB',ident,peer,km.store.proof(ident))
            km.store.activate('AB',ident,peer)
    result=a.ksa.get_keys('alice','bob',number,size)
    assert all(len(base64.b64decode(k['key']))==size//8 for k in result['keys'])
    assert b.ksa.retrieve_keys('bob','alice',[k['key_ID'] for k in result['keys']])==result
    for km in (a,b):
        rows=km.store.db.execute("SELECT material FROM keys WHERE state='consumed'").fetchall()
        assert len(rows)==count and all(row['material'] is None for row in rows)
    with pytest.raises(DeliveryError):b.ksa.retrieve_keys('bob','alice',[result['keys'][0]['key_ID']])


def test_variable_direct_insufficient_batch_does_not_partially_consume(pair):
    _,a,b=pair
    with pytest.raises(DeliveryError):a.ksa.get_keys('alice','bob',2,512)
    for km in (a,b):
        assert km.store.summary()['AB']['available']['count']==2
        assert km.store.db.execute('SELECT count(*) FROM grants').fetchone()[0]==0


def test_split_tail_is_identical_reusable_and_combines_without_loss(pair):
    import base64
    _,a,b=pair
    initial=a.store.pool_status('AB')['available_bits']
    first=a.ksa.get_keys('alice','bob',1,128)
    assert b.ksa.retrieve_keys('bob','alice',[first['keys'][0]['key_ID']])==first
    fragments=[]
    for km in (a,b):
        rows=km.store.db.execute("SELECT id,material,expires FROM keys WHERE state='available' AND bits=128").fetchall()
        assert len(rows)==1
        fragments.append(tuple(rows[0]))
        assert km.store.pool_status('AB')['available_bits']==initial-128
    assert fragments[0][:2]==fragments[1][:2]
    second=a.ksa.get_keys('alice','bob',1,264)
    assert b.ksa.retrieve_keys('bob','alice',[second['keys'][0]['key_ID']])==second
    for km in (a,b):
        assert km.store.pool_status('AB')['available_bits']==initial-128-264
        assert km.store.db.execute("SELECT sum(length(material)*8) FROM keys WHERE state='available'").fetchone()[0]==120
    assert len(base64.b64decode(second['keys'][0]['key']))==33


def test_direct_delivery_splits_1024_bit_qkd_round_rows(pair):
    """Large per-round pool rows remain deliverable as smaller ETSI keys."""
    _,a,b=pair
    for km,peer in ((a,'B'),(b,'A')):
        # This test targets the 1024-bit round, not the fixture's older keys.
        for ident in ('one', 'two'):
            km.store.quarantine(ident)
        km.store.begin_round('AB','round-1024')
        km.store.ingest('AB','round-1024',bytes(range(128)),{})
        km.store.prepare('AB','round-1024',peer,km.store.proof('round-1024'))
        km.store.activate('AB','round-1024',peer)

    first=a.ksa.get_keys('alice','bob',1,256)
    assert b.ksa.retrieve_keys('bob','alice',[first['keys'][0]['key_ID']])==first
    for km in (a,b):
        available=km.store.db.execute("SELECT bits FROM keys WHERE state='available'").fetchall()
        assert [row['bits'] for row in available]==[768]

    remaining=a.ksa.get_keys('alice','bob',3,256)
    assert b.ksa.retrieve_keys('bob','alice',[key['key_ID'] for key in remaining['keys']])==remaining
    assert a.store.pool_status('AB')['available_bits']==0
    assert b.store.pool_status('AB')['available_bits']==0


def test_two_half_keys_use_one_block_and_never_reuse_bytes(pair):
    import base64
    _,a,b=pair
    for km in (a,b):km.store.quarantine('two')
    original=a.store._row('one')['material']
    results=[]
    for _ in range(2):
        result=a.ksa.get_keys('alice','bob',1,128)
        assert b.ksa.retrieve_keys('bob','alice',[result['keys'][0]['key_ID']])==result
        results.append(base64.b64decode(result['keys'][0]['key']))
    assert b''.join(results)==original
    for km in (a,b):assert km.store.pool_status('AB')['available_bits']==0
    with pytest.raises(DeliveryError):a.ksa.get_keys('alice','bob',1,128)


def test_concurrent_allocations_are_disjoint(pair):
    _, a, b = pair
    with ThreadPoolExecutor(2) as executor:
        results = list(executor.map(lambda _: a.ksa.get_keys('alice', 'bob'), range(2)))
    ids = [r['keys'][0]['key_ID'] for r in results]
    assert len(set(ids)) == 2
    assert a.store.summary()['AB']['consumed']['count'] == 2
    assert b.store.summary()['AB']['consumed']['count'] == 2
    with pytest.raises(DeliveryError):
        a.ksa.get_keys('alice', 'bob')


def test_reverse_delivery(pair):
    _, a, b = pair
    result = b.ksa.get_keys('bob', 'alice')
    ident = result['keys'][0]['key_ID']
    assert a.ksa.retrieve_keys('alice', 'bob', [ident]) == result


def test_http_bounds_without_sockets():
    from distributed_qkdn.node.interfaces.etsi014 import read_http
    class Connection:
        def __init__(self, value):
            self.value = bytearray(value)
        def settimeout(self, value):
            pass
        def recv(self, size):
            result = bytes(self.value[:size])
            del self.value[:size]
            return result
    for headers in [b'Transfer-Encoding: chunked', b'Content-Length: 20000',
                    b'Content-Length: 0\r\nContent-Length: 0', b'Bad Header: x']:
        with pytest.raises(ValueError):
            read_http(Connection(b'GET / HTTP/1.1\r\nHost: local\r\n'+headers+b'\r\n\r\n'))
