"""Isolated production KM lifecycle checks with synthetic keys, no network traffic."""
import json
import os
from pathlib import Path
import tempfile
import time

from distributed_qkdn.node.km import KeyManager
from distributed_qkdn.node.km.delivery import Delivery, DeliveryError


def check(directory, clock=time.time, wait=time.sleep):
    path = Path(directory)/'expiry.sqlite3'
    settings = {'key_ttl_seconds': 6, 'reservation_ttl_seconds': 1, 'capacity_bits': 2048}
    km = KeyManager(path, 'expiry-A', {'AB': 'expiry-B'}, settings)
    # Store exposes an injectable clock for precise boundary checks in local tests.
    km.store.clock = clock
    saes = [{'id': 'master', 'node': 'expiry-A', 'peers': ['slave']},
            {'id': 'slave', 'node': 'expiry-B', 'peers': ['master']}]
    links = [{'id': 'AB', 'tx': 'expiry-A', 'rx': 'expiry-B'}]
    def no_peer(target):
        raise AssertionError('expired keys must never reach peer delivery')
    def attach():
        km.store.clock = clock
        return Delivery(km, 'expiry-A', saes, links, no_peer)
    delivery = attach()
    completed = []
    def reject(action, status=None):
        try: action()
        except ValueError as error:
            if status is not None and (not isinstance(error, DeliveryError) or error.status != status):
                raise AssertionError('unexpected lifecycle rejection') from None
        else:
            raise AssertionError('expired or consumed material became usable')
    def until(deadline):
        timeout = time.monotonic()+15
        while clock() < deadline:
            if time.monotonic() > timeout: raise AssertionError('expiry deadline did not advance')
            wait(min(.1, deadline-clock()))
    def available(ident):
        km.store.begin_round('AB', ident)
        km.store.ingest('AB', ident, os.urandom(32), {})
        km.store.prepare('AB', ident, 'expiry-B', km.store.proof(ident))
        km.store.activate('AB', ident, 'expiry-B')
    try:
        for ident in ('unused', 'reservation', 'grant-source'): available(ident)
        km.store.reserve('reservation', 'reservation-tx')
        km.store.reserve('grant-source', 'grant-tx')
        km.ksa.create_grant('expired-grant', 'grant-source', 'grant-tx', 'master', 'slave')
        reservation_deadline = km.store._row('reservation')['reserved_until']
        key_deadline = max(r[0] for r in km.store.db.execute('SELECT expires FROM keys'))
        until(reservation_deadline+.01)
        km.store.expire()
        assert km.store._row('reservation')['state'] == 'uncertain'
        reject(lambda: km.store.reserve('reservation', 'new-tx'))
        reject(lambda: km.store.consume('reservation', 'reservation-tx'))
        assert km.store.pool_status('AB')['used_bits'] == 512
        completed.append('reservation expiry quarantines and does not free capacity')
        until(key_deadline+.01)
        km.store.expire()
        for ident in ('unused', 'reservation'):
            row = km.store._row(ident)
            assert row['state'] == 'expired' and row['material'] is None
            reject(lambda ident=ident: km.store.reserve(ident, 'expired-tx'))
        assert km.store.pool_status('AB')['used_bits'] == 0
        reject(lambda: delivery.get_keys('master', 'slave'), 503)
        completed.append('expired keys are unavailable for allocation and release occupied capacity')
        reject(lambda: delivery.retrieve_batch('master', 'slave', ['expired-grant'], master_side=True), 400)
        grant = km.store.db.execute('SELECT state,material FROM grants WHERE id=?', ('expired-grant',)).fetchone()
        assert tuple(grant) == ('expired', None)
        assert km.store._row('grant-source')['state'] == 'consumed'
        completed.append('expired grants reject retrieval and clear stored material')
        km.store.close()
        km = KeyManager(path, 'expiry-A', {'AB': 'expiry-B'}, settings)
        delivery = attach()
        reject(lambda: delivery.get_keys('master', 'slave'), 503)
        reject(lambda: delivery.retrieve_batch('master', 'slave', ['expired-grant'], master_side=True), 400)
        reject(lambda: km.store.consume('grant-source', 'grant-tx'))
        completed.append('restart preserves expiry and consumed-key tombstones')
        available('fresh')
        km.store.reserve('fresh', 'fresh-tx')
        km.ksa.create_grant('fresh-grant', 'fresh', 'fresh-tx', 'master', 'slave')
        assert len(km.ksa.retrieve('fresh-grant', 'master', 'slave')) == 32
        reject(lambda: km.ksa.retrieve('fresh-grant', 'master', 'slave'))
        completed.append('fresh local grants still work and remain one-time')
        return {'status': 'passed', 'checks': completed, 'isolated': True,
                'key_ttl_seconds': 6, 'reservation_ttl_seconds': 1,
                'scope': 'Production KM APIs in a temporary database; synthetic keys; no live pools or HTTPS exercised.'}
    finally:
        km.store.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='qkdn-expiry-') as directory:
        print(json.dumps(check(directory)))
