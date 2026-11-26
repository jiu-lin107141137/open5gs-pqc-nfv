"""Grant expiry metadata, delivery window policy, failure reasons and safe ETSI audit lines.

Background: 2026-11-26 formal run (VM A incident report) - enc_keys handed out grants with
~30 s left; the SBI client held them past expiry and dec_keys answered HTTP 400.
"""
import json
import time
import uuid

import pytest

from distributed_qkdn.config.km import delivery_window, policy
from distributed_qkdn.node.interfaces.etsi014 import ETSIServer, audit_record, fingerprint
from distributed_qkdn.node.km import KeyManager
from distributed_qkdn.node.km.delivery import Delivery, DeliveryError

SAES = [{'id': 'alice', 'node': 'A', 'peers': ['bob']},
        {'id': 'bob', 'node': 'B', 'peers': ['alice']}]
LINKS = [{'id': 'AB', 'tx': 'A', 'rx': 'B'}]


def make_pair(tmp_path, settings=None):
    km_a = KeyManager(tmp_path/'a.db', 'A', {'AB': 'B'}, settings)
    km_b = KeyManager(tmp_path/'b.db', 'B', {'AB': 'A'}, settings)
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
    return km_a, km_b


@pytest.fixture
def pair(tmp_path):
    a, b = make_pair(tmp_path)
    yield a, b
    a.store.close()
    b.store.close()


def set_expiry(kms, ident, expires):
    for km in kms:
        with km.store.db:
            km.store.db.execute('UPDATE keys SET expires=? WHERE id=?', (expires, ident))


def test_grant_expiry_is_returned_identically_on_both_sides(pair):
    a, b = pair
    result = a.ksa.get_keys('alice', 'bob')
    item = result['keys'][0]
    expires = item['key_ID_extension']['expires']
    assert time.time() + delivery_window() < expires <= time.time() + 3600
    row = a.store.db.execute('SELECT expires FROM grants WHERE id=?', (item['key_ID'],)).fetchone()
    assert row['expires'] == expires
    assert b.ksa.retrieve_keys('bob', 'alice', [item['key_ID']]) == result


def test_delivery_window_policy(tmp_path):
    assert delivery_window() == 30
    assert delivery_window({'key_ttl_seconds': 6}) == 2
    assert delivery_window({'delivery_window_seconds': 600}) == 600
    for bad in (0, -1, 3600, float('inf'), '600', True):
        with pytest.raises(ValueError):
            policy({'delivery_window_seconds': bad})
    a, b = make_pair(tmp_path, {'delivery_window_seconds': 600})
    try:
        set_expiry((a, b), 'one', time.time() + 300)      # older key: too short for the window
        result = a.ksa.get_keys('alice', 'bob')
        row = a.store.db.execute('SELECT source_key FROM grants WHERE id=?', (result['keys'][0]['key_ID'],)).fetchone()
        assert row['source_key'] == 'two'
        assert result['keys'][0]['key_ID_extension']['expires'] > time.time() + 600
        assert a.ksa.delivery.status('alice', 'bob')['stored_key_count'] == 0   # 'one' no longer counted
        with pytest.raises(DeliveryError) as error:
            a.ksa.get_keys('alice', 'bob')
        assert error.value.status == 503
    finally:
        a.store.close()
        b.store.close()


def test_failure_reasons(pair):
    a, b = pair
    first = a.ksa.get_keys('alice', 'bob')['keys'][0]['key_ID']
    b.ksa.retrieve_keys('bob', 'alice', [first])
    with pytest.raises(DeliveryError) as error:
        b.ksa.retrieve_keys('bob', 'alice', [first])
    assert (error.value.status, error.value.code, error.value.reason) == (400, 'key_unavailable_or_unauthorized', 'delivered')
    with pytest.raises(DeliveryError) as error:
        b.ksa.retrieve_keys('bob', 'alice', [str(uuid.uuid4())])
    assert error.value.reason == 'missing'
    second = a.ksa.get_keys('alice', 'bob')['keys'][0]['key_ID']
    with b.store.db:
        b.store.db.execute('UPDATE grants SET expires=? WHERE id=?', (time.time() - 1, second))
    with pytest.raises(DeliveryError) as error:
        b.ksa.retrieve_keys('bob', 'alice', [second])
    assert (error.value.status, error.value.reason) == (400, 'expired')
    assert DeliveryError(400, 'x', reason='free text').reason is None


def test_audit_lines_identify_keys_without_material(pair):
    a, b = pair
    server_a, server_b = ETSIServer(None, a.ksa), ETSIServer(None, b.ksa)
    audit = {}
    started = time.monotonic()
    result = server_a.dispatch('alice', 'POST', '/api/v1/keys/bob/enc_keys', b'{"number":1,"size":256}', audit)
    ident = result['keys'][0]['key_ID']
    enc = audit_record('A', 'alice', 'enc_keys', 200, audit, result, None, started)
    assert enc['peer'] == 'bob' and enc['reason'] == 'ok' and enc['node'] == 'A'
    assert enc['keys'] == [{'key_ID': ident, 'fingerprint': fingerprint('alice', ident),
                            'expires': enc['keys'][0]['expires']}]
    assert enc['keys'][0]['expires'].endswith('Z')

    body = json.dumps({'key_IDs': [{'key_ID': ident}]}).encode()
    audit = {}
    server_b.dispatch('bob', 'POST', '/api/v1/keys/alice/dec_keys', body, audit)
    audit = {}
    with pytest.raises(DeliveryError) as error:
        server_b.dispatch('bob', 'POST', '/api/v1/keys/alice/dec_keys', body, audit)
    dec = audit_record('B', 'bob', 'dec_keys', 400, audit, {'message': error.value.message, 'code': error.value.code},
                       error.value, started)
    # Same fingerprint on both sides and the same value the NF logs for identity "alice|<key_ID>".
    assert dec['keys'] == [{'key_ID': ident, 'fingerprint': enc['keys'][0]['fingerprint']}]
    assert (dec['code'], dec['reason']) == ('key_unavailable_or_unauthorized', 'delivered')

    text = json.dumps(enc) + json.dumps(dec)
    material = result['keys'][0]['key']
    assert material not in text and '"key"' not in text and 'eHh4' not in text and 'eXl5' not in text
    invalid = audit_record('B', 'bob', 'invalid', 400, {}, {'message': 'invalid request'}, None, started)
    assert invalid['reason'] == 'invalid_request' and 'keys' not in invalid


def test_pool_horizon_excludes_material_inside_delivery_window(pair):
    """2026-11-27 trial: a batch generated together sat at the generation target, entered the
    300 s delivery window together, enc_keys refused it (insufficient_local_keys) while the
    generator still counted it as stock. Stock must be counted beyond window + refresh_ahead."""
    a, b = pair
    now = time.time()
    set_expiry((a, b), 'one', now + 200)        # inside a 300 s window: not deliverable
    set_expiry((a, b), 'two', now + 1000)
    bits = {'one': 256, 'two': 256}
    status = a.store.pool_status('AB')
    assert 'deliverable_bits' not in status and status['available_bits'] == sum(bits.values())
    assert a.store.pool_status('AB', 300)['deliverable_bits'] == 256
    assert a.store.pool_status('AB', 1200)['deliverable_bits'] == 0
    assert a.store.pool_status('AB', 0)['deliverable_bits'] == 512
    for bad in (-1, 3600, float('nan'), '300', True):
        with pytest.raises(ValueError):
            a.store.pool_status('AB', bad)


def test_generation_refresh_horizon_settings():
    from distributed_qkdn.config.generation import settings
    km = {'key_ttl_seconds': 3600, 'delivery_window_seconds': 300}
    assert settings({}, km)['refresh_horizon_seconds'] == 300
    assert settings({'refresh_ahead_seconds': 900}, km)['refresh_horizon_seconds'] == 1200
    assert settings({}, {})['refresh_horizon_seconds'] == 30
    for bad in (-1, 3300, float('inf'), '900', None):
        with pytest.raises(ValueError):
            settings({'refresh_ahead_seconds': bad}, km)
    with pytest.raises(ValueError):
        settings({'refresh_horizon_seconds': 10}, km)     # derived value is not a setting


def test_generation_worker_refills_before_batch_leaves_delivery_window():
    import threading
    from types import SimpleNamespace
    from distributed_qkdn.config.generation import settings
    from distributed_qkdn.manager.generation import GenerationWorker
    cfg = settings({'target_bits': 512, 'resume_bits': 256, 'refresh_ahead_seconds': 900},
                   {'key_ttl_seconds': 3600, 'delivery_window_seconds': 300})
    # Full pool by raw count, but nothing lasts beyond the 1200 s horizon.
    pool = {'available_bits': 512, 'used_bits': 512, 'capacity_bits': 4096, 'deliverable_bits': 0}
    seen = []
    control = SimpleNamespace(record={'pending': None, 'blocked': False, 'mode': 'running',
                                      'parameters': {'output_bits': 256}}, link={'tx': 'A', 'rx': 'B'})

    class Client:
        def __init__(self, name):
            pass

        def request(self, node, rp, op, payload):
            seen.append(payload)
            return dict(pool)

        def shutdown(self):
            pass
    rounds = []
    manager = SimpleNamespace(command_pending={'AB': threading.Event()}, controller_round_locks={'AB': threading.Lock()},
                              stopped=threading.Event(), controller_controls={'AB': control}, make_client=Client,
                              run_round_locked=lambda ident: rounds.append(ident) or
                              {'state': 'complete', 'kma_state': 'available', 'configuration_version': 1, 'output_bits': 256})
    w = GenerationWorker('AB', manager, cfg)
    w.step()
    assert rounds == ['AB'] and seen[0] == {'link': 'AB', 'horizon_seconds': 1200}
    pool['deliverable_bits'] = 512                       # refilled beyond the horizon
    w.step()
    assert rounds == ['AB'] and w.status()['state'] == 'target_reached'
