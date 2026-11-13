import asyncio
import time
from dataclasses import replace
import pytest
from qkdn_simulator.key_management.kma.store import KMAKeyStore, LinkKeyStores
from qkdn_simulator.key_management.key_models import KMAKey, StorageState as S
from qkdn_simulator.key_management.lifecycle import PoolLifecycle
from qkdn_simulator.key_management.grants import GrantStore
from qkdn_simulator.key_management.supply import KeySupply


class NoHistoryScan(dict):
    def values(self):
        raise AssertionError('hot path scanned historical values')
    def items(self):
        raise AssertionError('hot path scanned historical items')
    def __iter__(self):
        raise AssertionError('hot path iterated history')


@pytest.mark.parametrize('linked',[False,True])
def test_active_paths_do_not_scan_large_history(linked):
    async def run():
        store=LinkKeyStores(8192) if linked else KMAKeyStore(8192)
        if linked:store.register('AB','B')
        pool=store.pools['AB'] if linked else store
        life=PoolLifecycle(store)
        now=time.monotonic()
        original=None
        for i in range(10000):
            key=KMAKey(str(i),'A','B','AB',now,b'x'*32)
            original=key
            await store.put(key)
            await life.confirm(key.key_id,'B')
            await life.reserve([key.key_id],'B',str(i))
            await life.consume([key.key_id],str(i))
        assert not pool._active and not pool._reserved
        assert len(pool._expiry)<=64
        pool._keys=NoHistoryScan(pool._keys)
        assert not await store.put(original)  # replay history survives
        with pytest.raises(ValueError):
            await store.put(replace(original,key_material=b'y'*32))
        await store.put(KMAKey('live','A','B','AB',now,b'z'*32))
        async def send(peer,op,payload):
            assert op=='confirm'
            return {'matched':True}
        supply=KeySupply('A',store,{'sa':'A','sb':'B'},send)
        await supply.synchronize('B')
        assert [k.key_id for k in await life.available('B',256)]==['live']
        summary=await store.summary()
        assert summary['states']['consumed']==10000 and summary['available_keys']==1
        assert summary['stored_bits']==256
        await life.reserve(['live'],'B','pending')
        assert list(pool._reserved['pending'])==['live']
        life.ttl=0
        await life.expire()
        summary=await store.summary()
        assert summary['states']['expired']==1 and summary['stored_bits']==0
        assert not pool._reserved and not await store.available()
        with pytest.raises(ValueError):await life.consume(['live'],'pending')
        await store.mark_deleted('live')
        assert (await store.summary())['stored_keys']==10000
    asyncio.run(run())


def test_grant_expiry_and_counters_do_not_scan_history():
    grants=GrantStore()
    for i in range(10000):
        grants[str(i)]={'expires':10,'material':b'x'*32,'delivered':False}
        grants.deliver(str(i))
    assert len(grants.deadlines)<=64
    grants.values=lambda: (_ for _ in ()).throw(AssertionError('history scan'))
    grants['pending']={'expires':20,'material':b'y'*32,'delivered':False}
    assert grants.summary(15)=={'enabled':True,'pending':1,'delivered':10000,'expired':0}
    assert grants.summary(20)=={'enabled':True,'pending':0,'delivered':10000,'expired':1}
    assert grants['pending']['material']==b''
    assert grants.summary(25)['expired']==1
    with pytest.raises(ValueError):
        grants['pending']={'expires':30,'material':b'y'*32,'delivered':False}
