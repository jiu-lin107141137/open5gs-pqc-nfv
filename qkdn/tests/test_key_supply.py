import asyncio
import time
from dataclasses import replace
import pytest
from qkdn_simulator.key_management.kma.store import KMAKeyStore
from qkdn_simulator.key_management.key_models import KMAKey, StorageState as S
from qkdn_simulator.key_management.supply import KeySupply, DeliveryError


def test_supply_lifecycle_and_failures():
    async def run():
        registry = {'sa':'A', 'sb':'B', 'other':'B'}
        services = {}
        stores = {n:KMAKeyStore(8192) for n in 'AB'}
        lose_commit = False
        async def send(source, peer, operation, payload):
            result = await services[peer].handle(source, operation, payload)
            if lose_commit and operation=='commit':
                raise OSError('lost commit acknowledgement')
            return result
        for node in 'AB':
            async def route(peer, op, data, source=node):
                return await send(source, peer, op, data)
            services[node] = KeySupply(node, stores[node], registry, route)
        async def add(ident, mismatch=False, age=0):
            for node,peer in [('A','B'),('B','A')]:
                material = b'x'*32 if not (mismatch and node=='B') else b'y'*32
                await stores[node].put(KMAKey(ident,node,peer,'AB',time.monotonic()-age,material))
        await add('mismatch', True)
        await add('expired', age=301)
        await services['A'].synchronize('B')
        assert not await stores['A'].available()
        assert (await stores['A'].get('expired')).state == S.EXPIRED
        await add('one')
        a = await services['A'].get_keys('sa','sb')
        ids = [k['key_ID'] for k in a['keys']]
        assert (await stores['A'].get('one')).state == S.CONSUMED
        assert not (await stores['A'].get('one')).key_material
        with pytest.raises(DeliveryError) as unauthorized:
            await services['B'].retrieve('other','sa',ids)
        assert unauthorized.value.status == 401
        with pytest.raises(DeliveryError):
            await services['B'].retrieve('sb','sa',ids+['missing'])
        b = await services['B'].retrieve('sb','sa',ids)
        assert a == b
        with pytest.raises(DeliveryError):
            await services['B'].retrieve('sb','sa',ids)
        with pytest.raises(ValueError):
            await add('one')
        await add('reverse')
        reverse = await services['B'].get_keys('sb','sa')
        assert reverse == await services['A'].retrieve('sa','sb',[reverse['keys'][0]['key_ID']])
        await add('race')
        result = await asyncio.gather(services['A'].get_keys('sa','sb'),
                                      services['B'].get_keys('sb','sa'), return_exceptions=True)
        assert sum(isinstance(r,dict) for r in result)==1
        await add('uncertain')
        lose_commit = True
        with pytest.raises(OSError):
            await services['A'].get_keys('sa','sb')
        assert (await stores['A'].get('uncertain')).state == S.RESERVED
        assert (await stores['B'].get('uncertain')).state == S.CONSUMED
        lose_commit = False
        with pytest.raises(DeliveryError):
            await services['A'].get_keys('sa','sb')
        # Prepared transaction replay is idempotent; altered plans are rejected.
        plan = list(services['A'].transactions.values())[-1]
        assert await services['B'].handle('A','commit',{'tx':plan['tx']}) == {'committed':True}
        with pytest.raises(ValueError):
            await services['B'].handle('A','prepare',dict(plan, master='sb',slave='sa'))
    asyncio.run(run())


def test_etsi014_real_proxy():
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, OPENSSL_CONF=str(root/'qkdn_simulator/gateway/openssl.cnf'))
    result = subprocess.run([sys.executable,'-m','qkdn_simulator.experiments.key_delivery'],
                            cwd=root,env=env,capture_output=True,text=True,timeout=40)
    assert result.returncode==0, result.stdout+'\n'+result.stderr
    report = json.loads(result.stdout)
    assert all(report[k] for k in ('matching_keys','reverse_delivery','wrong_recipient_rejected',
                                  'repeat_retrieval_rejected','invalid_requests_rejected','proxy_stopped'))
    assert report['transport']['messages']['Kx-1']>0
    for handshakes in report['sae_handshakes'].values():
        assert handshakes
        assert all(e['group']=='X25519MLKEM768' and e['peer_signature']=='ML-DSA-65' for e in handshakes)


def test_expiry_and_deleted_key_cannot_reenter_pool():
    async def run():
        store = KMAKeyStore(1024)
        key = KMAKey('original','A','B','AB',time.monotonic(),b'a'*32)
        assert await store.put(key)
        await store.mark_deleted(key.key_id)
        assert not await store.put(key)
        assert not await store.records()
        async def unused(*args):
            raise AssertionError('unexpected socket operation')
        supply = KeySupply('A',store,{'sa':'A','sb':'B'},unused,clock=lambda:10)
        supply.grants['expired'] = {'master':'sb','slave':'sa','material':b'x'*32,
                                    'expires':9,'delivered':False}
        with pytest.raises(DeliveryError) as error:
            await supply.retrieve('sa','sb',['expired'])
        assert error.value.status==400 and supply.grants['expired']['material']==b''
        await store.put(replace(key,key_id='reserved',created_monotonic=time.monotonic()-1))
        await supply.pool.confirm('reserved','B')
        await supply.pool.reserve(['reserved'],'B','tx')
        supply.pool.ttl=.01
        with pytest.raises(ValueError):
            await supply.pool.consume(['reserved'],'tx')
        assert (await store.get('reserved')).state==S.EXPIRED
    asyncio.run(run())


def test_link_pools_isolate_capacity_peer_and_lifecycle():
    from qkdn_simulator.key_management.kma.store import LinkKeyStores, KeyPoolFull
    from qkdn_simulator.key_management.lifecycle import PoolLifecycle
    async def run():
        store = LinkKeyStores(256)
        store.register('AB1','B')
        store.register('AB2','B')
        store.register('AC','C')
        def key(ident, link, peer):
            return KMAKey(ident,'A',peer,link,time.monotonic(),b'x'*32)
        await store.put(key('one','AB1','B'))
        with pytest.raises(KeyPoolFull):
            await store.put(key('overflow','AB1','B'))
        await store.put(key('two','AB2','B'))
        await store.put(key('three','AC','C'))
        with pytest.raises(ValueError):
            await store.put(key('wrong','AC','B'))
        with pytest.raises(ValueError):
            await store.put(key('one','AB2','B'))
        assert store.capacity_for_peer('B')==512
        assert store.capacity_for_peer('C')==256
        lifecycle = PoolLifecycle(store)
        for ident,peer in [('one','B'),('two','B'),('three','C')]:
            await lifecycle.confirm(ident,peer)
        with pytest.raises(ValueError):
            await lifecycle.reserve(['one','three'],'B','bad')
        assert len(await store.available('B'))==2
        await lifecycle.reserve(['one','two'],'B','tx')
        await lifecycle.consume(['one','two'],'tx')
        pools = await store.link_summaries()
        assert pools['AB1']['stored_bits']==pools['AB2']['stored_bits']==0
        assert pools['AB1']['states']['consumed']==pools['AB2']['states']['consumed']==1
        assert pools['AC']['stored_bits']==256 and pools['AC']['available_keys']==1
        assert (await store.get('three')).link_id=='AC'
        await store.mark_deleted('one')
        assert (await store.summary())['stored_bits']==256
    asyncio.run(run())


def test_synchronization_bounds_and_skips_unmatched_prefix():
    async def run():
        store = KMAKeyStore(262144)
        calls = []
        async def send(peer, operation, payload):
            calls.append(payload['id'])
            return {'matched':int(payload['id']) >= 64}
        supply = KeySupply('A', store, {'sa':'A','sb':'B'}, send)
        for i in range(1024):
            await store.put(KMAKey(str(i),'A','B','AB',time.monotonic(),b'x'*32))
        for count in (32,64,96):
            await supply.synchronize('B')
            assert len(calls) == count
        assert len(await store.available('B')) == 32
        assert (await store.get('0')).state == S.BUFFERED
    asyncio.run(run())
