"""Local microbenchmark: fixed live set, growing retained history. No secrets."""
import asyncio
import json
import statistics
import time
from qkdn_simulator.key_management.kma.store import KMAKeyStore
from qkdn_simulator.key_management.key_models import KMAKey
from qkdn_simulator.key_management.lifecycle import PoolLifecycle


async def measure(history):
    store=KMAKeyStore(32768)
    lifecycle=PoolLifecycle(store)
    for i in range(history):
        key=KMAKey(str(i),'A','B','AB',time.monotonic(),b'x'*32)
        await store.put(key)
        await lifecycle.confirm(key.key_id,'B')
        await lifecycle.reserve([key.key_id],'B','transaction')
        await lifecycle.consume([key.key_id],'transaction')
    for i in range(32):
        key=KMAKey('live-'+str(i),'A','B','AB',time.monotonic(),b'x'*32)
        await store.put(key)
        await lifecycle.confirm(key.key_id,'B')
    samples=[]
    for i in range(500):
        start=time.perf_counter_ns()
        await lifecycle.expire()
        await store.buffered('B')
        assert len(await store.available('B'))==32
        assert (await store.summary())['states']['consumed']==history
        key=KMAKey('probe-'+str(i),'A','B','AB',time.monotonic(),b'x'*32)
        await store.put(key)
        await store.mark_deleted(key.key_id)
        samples.append((time.perf_counter_ns()-start)/1000)
    return {'consumed_history':history,'active_keys':32,
            'median_cycle_us':round(statistics.median(samples),2),
            'expiry_heap_entries':len(store._expiry)}


async def main():
    print(json.dumps([await measure(n) for n in (0,10000,50000)],indent=2))


if __name__=='__main__':asyncio.run(main())
