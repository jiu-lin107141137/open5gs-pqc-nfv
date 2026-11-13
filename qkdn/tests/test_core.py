import asyncio
from dataclasses import FrozenInstanceError
import sys
from functools import wraps
import time

import pytest

from qkdn_simulator import LinkConfig, NodeConfig, SimulationConfig, SimulationController
from qkdn_simulator.key_management.key_models import KMAKey, StorageState
from qkdn_simulator.key_management.kma import KMAKeyStore, KeyPoolFull
from qkdn_simulator.quantum.engines.abstract import AbstractQKDEngine


def async_test(function):
    @wraps(function)
    def run():
        return asyncio.run(function())
    return run


def config(**link_options):
    return SimulationConfig((NodeConfig('A'), NodeConfig('B')), (LinkConfig('AB', 'A', 'B', **link_options),))


def test_python():
    assert sys.version_info[:2] == (3, 10)


def test_roles():
    sim = SimulationController(config())
    km = sim.network.nodes['A'].key_manager
    assert km.kma is not km.ksa and km.control is not km.kma
    assert sim.controller is not sim.manager
    assert sim.controller.routing_control == 'deferred'
    assert sim.manager.security == 'deferred'
    with pytest.raises(TypeError):
        sim.network.nodes['C'] = sim.network.nodes['A']


@async_test
async def test_matching():
    sim = SimulationController(config(secret_key_rate_bps=25600))
    await sim.run(0.09)
    a = await sim.network.nodes['A'].key_manager.kma.key_store.records()
    b = await sim.network.nodes['B'].key_manager.kma.key_store.records()
    assert len(a) >= 2 and len(a) == len(b)
    assert [(k.key_id, k.key_material) for k in a] == [(k.key_id, k.key_material) for k in b]
    assert all(k.size_bits == 256 and k.peer_id == 'B' and k.owner_id == 'A' for k in a)
    assert all(k.state == StorageState.BUFFERED and not k.synchronized for k in a)
    assert await sim.network.nodes['A'].key_manager.kma.key_store.available() == []
    assert 'key_material=' not in repr(a[0])
    with pytest.raises(FrozenInstanceError):
        a[0].peer_id = 'evil'
    with pytest.raises(NotImplementedError):
        await sim.network.nodes['A'].key_manager.ksa.request_key('B', 256)


@async_test
async def test_runtime():
    sim = SimulationController(config(secret_key_rate_bps=2560))
    start = time.monotonic()
    stats = await sim.run(0.24)
    elapsed = time.monotonic() - start
    assert elapsed >= 0.24
    assert 1 <= stats['links']['AB']['generated_blocks'] <= int(elapsed / 0.1)
    assert not sim.running and all(t.done() for t in sim._tasks)
    assert not sim.network.nodes['A'].key_manager.control.running
    with pytest.raises(RuntimeError):
        await sim.start()


@async_test
async def test_delay_and_unavailability():
    sim = SimulationController(config(secret_key_rate_bps=25600, delay_seconds=0.2))
    await sim.run(0.06)
    assert sim.network.links['AB'].generated_blocks == 1
    assert sim.network.links['AB'].delivered_blocks == 0
    sim = SimulationController(config(secret_key_rate_bps=25600, availability=0))
    await sim.run(0.06)
    assert sim.network.links['AB'].generated_blocks == 0
    assert sim.network.links['AB'].unavailable_slots > 0


def test_reproducibility():
    c = config().links[0]
    a, b = AbstractQKDEngine(c, 12), AbstractQKDEngine(c, 12)
    for _ in range(5):
        assert a.is_available() == b.is_available()
        assert a.generate(1.0) == b.generate(1.0)
    other = AbstractQKDEngine(LinkConfig('other', 'A', 'B'), 12)
    assert a.generate(1.0).key_id != other.generate(1.0).key_id


@async_test
async def test_topology():
    sim = SimulationController(SimulationConfig(
        tuple(NodeConfig(n) for n in 'ABCDEZ'),
        tuple(LinkConfig(a+b, a, b, secret_key_rate_bps=25600) for a,b in zip('ABCD','BCDE')) +
        (LinkConfig('parallel', 'A', 'B', secret_key_rate_bps=25600),)))
    await sim.run(0.06)
    assert len(sim.network.nodes) == 6 and len(sim.network.links) == 5
    assert len(sim.network.nodes['B'].modules) == 3
    assert await sim.network.nodes['Z'].key_manager.kma.key_store.used_bits() == 0
    assert all(l.delivered_blocks > 0 for l in sim.network.links.values())


@async_test
async def test_pool():
    store = KMAKeyStore(16)
    keys = [KMAKey(str(i), 'A', 'B', 'AB', 1.0, bytes([i])) for i in range(10)]
    results = await asyncio.gather(*(store.put(k) for k in keys), return_exceptions=True)
    assert results.count(True) == 2
    assert sum(isinstance(r, KeyPoolFull) for r in results) == 8
    assert await store.used_bits() == 16
    assert not await store.put(keys[0])
    with pytest.raises(ValueError, match='conflicting'):
        await store.put(KMAKey('0', 'A', 'B', 'AB', 1.0, b'X'))
    await store.mark_deleted('0')
    await store.mark_deleted('0')
    assert await store.used_bits() == 8
    with pytest.raises(KeyError):
        await store.get('0')


@async_test
async def test_pool_saturation():
    sim = SimulationController(SimulationConfig((NodeConfig('A', key_pool_capacity_bits=256), NodeConfig('B')),
        (LinkConfig('AB', 'A', 'B', secret_key_rate_bps=25600),)))
    stats = await sim.run(0.08)
    assert stats['nodes']['A']['stored_bits'] == 256
    assert stats['nodes']['A']['dropped_blocks'] > 0
    assert stats['nodes']['B']['stored_bits'] > 256


@async_test
async def test_backpressure_and_cancel():
    sim = SimulationController(config(secret_key_rate_bps=256000, queue_capacity=1))
    gate = asyncio.Event()
    async def blocked_acquire(*args):
        await gate.wait()
    sim.network.nodes['A'].key_manager.kma.acquire = blocked_acquire
    runner = asyncio.create_task(sim.run(30))
    await asyncio.sleep(0.04)
    assert sim.network.nodes['A'].modules['AB'].queue.qsize() == 1
    assert sim.network.links['AB'].generated_blocks <= 3
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner
    assert all(t.done() for t in sim._tasks)
    for node in sim.network.nodes.values():
        for module in node.modules.values():
            await asyncio.wait_for(module.queue.join(), 0.1)
    await sim.stop()


@async_test
async def test_worker_failure():
    sim = SimulationController(config(secret_key_rate_bps=25600))
    async def fail(*args):
        raise RuntimeError('injected failure')
    sim.network.nodes['A'].key_manager.kma.acquire = fail
    with pytest.raises(RuntimeError, match='injected failure'):
        await asyncio.wait_for(sim.run(30), 1)
    assert not sim.running and all(t.done() for t in sim._tasks)


@async_test
async def test_context_and_empty():
    sim = SimulationController(SimulationConfig((), ()))
    async with sim:
        assert sim.running
    assert not sim.running
    await SimulationController(SimulationConfig((), ())).run(0)


@pytest.mark.parametrize('kwargs', [dict(secret_key_rate_bps=float('nan')), dict(secret_key_rate_bps=float('inf')),
    dict(delay_seconds=float('nan')), dict(availability=float('nan')), dict(block_size_bits=7), dict(block_size_bits=8.0), dict(queue_capacity=1.5), dict(queue_capacity=0), dict(engine='unknown')])
def test_invalid_link(kwargs):
    with pytest.raises(ValueError):
        config(**kwargs)


def test_invalid_topology():
    with pytest.raises(ValueError):
        SimulationConfig((NodeConfig('A'),), (LinkConfig('AB','A','B'),))
    with pytest.raises(ValueError):
        SimulationConfig((NodeConfig('A'),NodeConfig('A')), ())
    with pytest.raises(ValueError):
        SimulationConfig((), (), metrics_interval_seconds=float('nan'))
