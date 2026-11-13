import asyncio
import time
import pytest
from qkdn_simulator.key_management.kma.store import LinkKeyStores
from qkdn_simulator.key_management.key_models import KMAKey, StorageState as S
from qkdn_simulator.key_management.supply import KeySupply, DeliveryError
from qkdn_simulator.key_management.relay import Relay


async def network(edges, counts):
    supplies = {}
    relays = {}
    saes = {'sa':'A','sd':'D','outsider':'D'}
    nodes = sorted({n for ends in edges.values() for n in ends})
    for node in nodes:
        store = LinkKeyStores(65536)
        for link,ends in edges.items():
            if node in ends:
                store.register(link,next(n for n in ends if n!=node))
        async def send(peer, op, payload, source=node):
            return await supplies[peer].handle(source,op,payload)
        supplies[node] = KeySupply(node,store,saes,send)
        async def relay_send(peer,op,payload,source=node):
            return await relays[peer].handle(source,op,payload)
        relays[node] = Relay(supplies[node],edges,relay_send)
        supplies[node].relay = relays[node]
        supplies[node].neighbors = set(store.peers.values())
    for link,count in counts.items():
        for i in range(count):
            for owner in edges[link]:
                peer = next(n for n in edges[link] if n!=owner)
                await supplies[owner].store.put(KMAKey(f'{link}-{i}',owner,peer,link,
                    time.monotonic(),bytes([i+1])*32))
    return supplies,relays


def test_relay_routing_consumption_and_identity():
    async def run():
        edges = {'AB':('A','B'),'BD':('B','D'),'AC':('A','C'),'CD':('C','D')}
        s,r = await network(edges,{'AB':2,'BD':1,'AC':1,'CD':1})
        master = await s['A'].get_keys('sa','sd')
        ids = [k['key_ID'] for k in master['keys']]
        with pytest.raises(DeliveryError) as error:
            await s['D'].retrieve('outsider','sa',ids)
        assert error.value.status==401
        slave = await s['D'].retrieve('sd','sa',ids)
        assert master==slave
        assert r['A'].last['route']==['A','B','D']
        assert r['A'].consumption=={'AB':2}
        assert r['B'].consumption=={'AB':2,'BD':1}
        assert r['D'].consumption=={'BD':1}
        assert (await s['A'].store.get('AC-0')).state==S.AVAILABLE
        with pytest.raises(DeliveryError):
            await s['D'].retrieve('sd','sa',ids)
        with pytest.raises(DeliveryError):
            await s['A'].get_keys('sa','sd')
        # Add one block to make the alternate route feasible.
        for owner,peer in [('A','C'),('C','A')]:
            await s[owner].store.put(KMAKey('AC-extra',owner,peer,'AC',time.monotonic(),b'z'*32))
        await s['A'].get_keys('sa','sd')
        assert r['A'].last['route']==['A','C','D']
        plan = next(iter(r['B'].sessions.values()))['plan']
        import base64
        replay = {'tx':plan['tx'],'ciphertext':base64.b64encode(bytes([3])*32).decode()}
        before = dict(r['B'].consumption)
        assert await r['B'].handle('A','relay_forward',replay)=={'delivered':True}
        assert before==r['B'].consumption
        with pytest.raises(ValueError):
            await r['B'].handle('A','relay_forward',dict(replay,ciphertext=base64.b64encode(b'z'*32).decode()))
        with pytest.raises(PermissionError):
            await r['B'].handle('D','relay_prepare',plan)
        with pytest.raises(PermissionError):
            await r['B'].handle('D','relay_forward',{'tx':plan['tx'],'ciphertext':'AA=='})
    asyncio.run(run())


def test_relay_uncertain_ack_never_reuses_keys():
    async def run():
        s,r = await network({'AB':('A','B'),'BD':('B','D')},{'AB':2,'BD':1})
        send = r['A'].send
        async def lost(peer,op,data):
            result = await send(peer,op,data)
            if op=='relay_forward':
                raise OSError('lost final ACK')
            return result
        r['A'].send = lost
        with pytest.raises((OSError,DeliveryError)):
            await s['A'].get_keys('sa','sd')
        assert not s['A'].grants and len(s['D'].grants)==1
        for supply in s.values():
            assert all(k.state==S.CONSUMED for k in await supply.store.records())
        assert r['A'].failed==1 and r['A'].completed==0
        event=r['A'].summary()['events'][-1]
        assert event['stage']=='forwarding' and event['route']==['A','B','D']
        assert 'reserved keys will not be reused' in event['reason']
        with pytest.raises(DeliveryError):
            await s['A'].get_keys('sa','sd')
    asyncio.run(run())


def test_relay_partial_prepare_and_concurrent_requests():
    async def run():
        s,r = await network({'AB':('A','B'),'BD':('B','D')},{'AB':2,'BD':1})
        send = r['A'].send
        async def fail(peer,op,data):
            if peer=='D' and op=='relay_prepare':
                raise OSError('peer disconnected')
            return await send(peer,op,data)
        r['A'].send=fail
        with pytest.raises((OSError,DeliveryError)):
            await s['A'].get_keys('sa','sd')
        assert not any(supply.grants for supply in s.values())
        assert all(k.state==S.RESERVED for k in await s['A'].store.records())
        assert not r['A'].consumption
        s,r = await network({'AB':('A','B'),'BD':('B','D')},{'AB':2,'BD':1})
        results = await asyncio.gather(s['A'].get_keys('sa','sd'),s['A'].get_keys('sa','sd'),return_exceptions=True)
        assert sum(isinstance(item,dict) for item in results)==1
        assert r['A'].completed==1
    asyncio.run(run())


def test_reverse_relay_batch_and_expired_reservation():
    async def run():
        s,r = await network({'AB':('A','B'),'BD':('B','D')},{'AB':3,'BD':6})
        master = await s['D'].get_keys('sd','sa',number=3)
        peer = await s['A'].retrieve('sa','sd',[k['key_ID'] for k in master['keys']])
        assert master==peer
        assert r['D'].last['route']==['D','B','A']
        assert r['D'].consumption=={'BD':6} and r['A'].consumption=={'AB':3}
        s,r = await network({'AB':('A','B'),'BD':('B','D')},{'AB':2,'BD':1})
        send = r['A'].send
        async def expire_before_forward(peer,op,payload):
            if op=='relay_forward':
                s['B'].pool.ttl=1e-12
            return await send(peer,op,payload)
        r['A'].send=expire_before_forward
        with pytest.raises(DeliveryError):
            await s['A'].get_keys('sa','sd')
        assert not any(supply.grants for supply in s.values())
        assert all(k.state in (S.EXPIRED,S.CONSUMED) for k in await s['B'].store.records())
    asyncio.run(run())


def test_dashboard_link_limit_changes_relay_route_and_never_restores_keys():
    from types import SimpleNamespace
    from qkdn_simulator.dashboard.pool_control import limit_link
    from qkdn_simulator.key_management.kma.store import KeyPoolFull
    async def run():
        edges = {'AB':('A','B'),'BD':('B','D'),'AC':('A','C'),'CD':('C','D')}
        supplies, relays = await network(edges,dict.fromkeys(edges,8))
        runtime = SimpleNamespace(supplies=supplies)
        await supplies['A'].get_keys('sa','sd')
        assert relays['A'].last['route'] == ['A','B','D']
        await limit_link(runtime,'B','AB',0)
        for owner in ('A','B'):
            pool = supplies[owner].store.pools['AB']
            assert (await pool.summary())['stored_bits'] == 0
            assert pool.key_limit == 0
            with pytest.raises(KeyPoolFull):
                peer = 'B' if owner=='A' else 'A'
                await pool.put(KMAKey('new',owner,peer,'AB',time.monotonic(),b'z'*32))
        await supplies['A'].get_keys('sa','sd')
        assert relays['A'].last['route'] == ['A','C','D']
        await limit_link(runtime,'A','AC',0)
        with pytest.raises(DeliveryError):
            await supplies['A'].get_keys('sa','sd')
        assert relays['A'].last['status'] == 'no feasible route'
        assert relays['A'].last['links'] == []
        event = relays['A'].summary()['events'][-1]
        assert event['stage']=='discovery' and event['requester']=='sa'
        assert event['route']==[] and 'synchronized keys' in event['reason']
        assert not {'key_ID','key_material','ciphertext','tx'} & set(event)
        await limit_link(runtime,'A','AB',None)
        assert (await supplies['A'].store.pools['AB'].summary())['stored_bits']==0
        for i in range(2):
            for owner,peer in [('A','B'),('B','A')]:
                await supplies[owner].store.put(KMAKey(f'refill-{i}',owner,peer,'AB',time.monotonic(),b'z'*32))
        await supplies['A'].get_keys('sa','sd')
        assert relays['A'].last['route']==['A','B','D']
        for limit in (-1, True, 257, 1.5):
            with pytest.raises(ValueError):
                await limit_link(runtime,'A','AB',limit)
        await supplies['B'].synchronize('D')
        key = (await supplies['B'].pool.available('D',256))[0]
        await supplies['B'].pool.reserve([key.key_id],'D','pending')
        with pytest.raises(ValueError):
            await limit_link(runtime,'B','BD',0)
        assert supplies['B'].store.pools['BD'].key_limit is None
        assert (await supplies['B'].store.get(key.key_id)).state == S.RESERVED
    asyncio.run(run())


def test_relay_skips_old_keys_unavailable_at_peer():
    async def run():
        s,r = await network({'AB':('A','B'),'BD':('B','D')},{'AB':40,'BD':40})
        await s['A'].synchronize('B')
        await s['A'].synchronize('B')
        # Prior uncertain work left one-sided reservations. Local AVAILABLE
        # alone must not keep selecting this stale prefix on every request.
        old=[f'AB-{i}' for i in range(32)]
        await s['B'].pool.reserve(old,'A','old-uncertain')
        master=await s['A'].get_keys('sa','sd')
        assert master==await s['D'].retrieve('sd','sa',[k['key_ID'] for k in master['keys']])
        for ident in old:
            assert (await s['B'].store.get(ident)).state==S.RESERVED
        assert r['A'].completed==1
    asyncio.run(run())
