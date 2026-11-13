import asyncio
from dataclasses import replace
import json
import random

import pytest

from qkdn_simulator import LinkConfig, NodeConfig, ProtocolConfig, SimulationConfig, SimulationController
from qkdn_simulator.quantum.engines.protocol import ProtocolQKDEngine
from qkdn_simulator.quantum.engines.postprocessing import (
    AuthenticationError, Message, TranscriptEndpoint, reconcile, syndrome, toeplitz,
)


def engine(seed=1, **options):
    return ProtocolQKDEngine(LinkConfig('AB', 'A', 'B', engine='protocol', protocol=ProtocolConfig(**options)), seed)


def test_protocol_output_and_reproducibility():
    a, b = engine(), engine()
    for i in range(3):
        key = a.generate(float(i))
        assert key == b.generate(float(i))
        assert key is not None and key.size_bits == 256
        assert key.metadata['raw_bits'] == 4096
        assert 1500 < key.metadata['sifted_bits'] < 2600
        assert key.metadata['sample_bits'] > 0
        assert key.metadata['reconciled_bits'] <= key.metadata['sifted_bits'] - key.metadata['sample_bits']
        assert key.metadata['syndrome_leak_bits'] == key.metadata['reconciled_bits'] / 7 * 3
        assert key.metadata['heuristic_budget_bits'] >= key.size_bits
        assert key.metadata['auth_messages'] == 8
        assert key.metadata['auth_tag_bits'] == 8 * 256
        assert key.metadata['authentication_simulated'] == 1
        assert 'key_material=' not in repr(key)


def test_syndrome_corrects_each_single_error():
    for value in range(128):
        bits = [(value >> i) & 1 for i in range(7)]
        assert reconcile(bits, [syndrome(bits)]) == bits
        for i in range(7):
            corrupted = bits.copy()
            corrupted[i] ^= 1
            assert reconcile(corrupted, [syndrome(bits)]) == bits


def test_toeplitz_matches_matrix():
    rng = random.Random(42)
    for n in (1, 7, 31, 128):
        bits = [rng.getrandbits(1) for _ in range(n)]
        seed = [rng.getrandbits(1) for _ in range(n + 16 - 1)]
        expected = [sum(bits[j] * seed[n-1+i-j] for j in range(n)) % 2 for i in range(16)]
        packed = bytes(sum(expected[i+j] << (7-j) for j in range(8)) for i in (0, 8))
        assert toeplitz(bits, seed, 16) == packed


@pytest.mark.parametrize('options,reason', [
    ({'detection_probability': 0}, 'insufficient_sifted_bits'),
    ({'bit_error_probability': 1}, 'qber'),
    ({'raw_bits': 128}, 'insufficient_entropy_budget'),
    ({'privacy_margin_bits': 10000}, 'insufficient_entropy_budget'),
    # All bits flipped leaves multi-bit errors that single-error decoding cannot fix.
    ({'bit_error_probability': 1, 'qber_threshold': 1}, 'verification'),
])
def test_abort_paths(options, reason):
    e = engine(**options)
    assert e.generate(1) is None
    assert e.last_statistics['abort_reason'] == reason
    assert e.last_statistics['output_bits'] == 0
    assert e.abort_counts == {reason: 1}


def test_actual_noise_is_corrected():
    e = engine(bit_error_probability=0.001)
    keys = [e.generate(i) for i in range(8)]
    assert any(k is not None and k.metadata['corrected_bits'] > 0 for k in keys)
    assert all(k is None or k.metadata['output_bits'] == 256 for k in keys)


@pytest.mark.parametrize('stage', ['bases', 'detections-bases', 'sample', 'estimate', 'syndromes', 'verification', 'verified', 'privacy-seed'])
def test_tampering_aborts_at_every_stage(stage):
    def corrupt(message):
        if json.loads(message.body)[2] == stage:
            return replace(message, body=message.body + b' ')
        return message
    e = engine()
    e.message_filter = corrupt
    assert e.generate(1) is None
    assert e.abort_counts == {'authentication': 1}


def test_authentication_binding_and_replay():
    sender, receiver = TranscriptEndpoint(b'fixture', 'session'), TranscriptEndpoint(b'fixture', 'session')
    message = sender.send('bases', [0, 1])
    assert receiver.receive('bases', message) == [0, 1]
    with pytest.raises(AuthenticationError):
        receiver.receive('bases', message)
    for endpoint, stage in [(TranscriptEndpoint(b'wrong', 'session'), 'bases'),
                            (TranscriptEndpoint(b'fixture', 'other'), 'bases'),
                            (TranscriptEndpoint(b'fixture', 'session'), 'sample')]:
        with pytest.raises(AuthenticationError):
            endpoint.receive(stage, message)


def test_previous_batch_replay_aborts():
    saved = []
    e = engine()
    def replay(message):
        if json.loads(message.body)[2] == 'bases':
            if saved:
                return saved[0]
            saved.append(message)
        return message
    e.message_filter = replay
    assert e.generate(1) is not None
    assert e.generate(2) is None
    assert e.abort_counts == {'authentication': 1}


def test_mixed_runtime_and_fail_closed_storage():
    async def run():
        sim = SimulationController(SimulationConfig(tuple(NodeConfig(n) for n in 'ABCD'), (
            LinkConfig('AB', 'A', 'B', engine='protocol'),
            LinkConfig('BC', 'B', 'C', secret_key_rate_bps=10000),
            LinkConfig('CD', 'C', 'D', engine='protocol', protocol=ProtocolConfig(bit_error_probability=1)),
        )))
        stats = await sim.run(0.25)
        assert stats['links']['AB']['delivered_blocks'] > 0
        assert stats['links']['BC']['delivered_blocks'] > 0
        assert stats['links']['CD']['generated_blocks'] == 0
        assert stats['links']['CD']['aborted_blocks'] > 0
        assert stats['links']['CD']['abort_reasons']['qber'] > 0
        a = await sim.network.nodes['A'].key_manager.kma.key_store.records()
        b = await sim.network.nodes['B'].key_manager.kma.key_store.records()
        assert {k.key_id: k.key_material for k in a} == {k.key_id: k.key_material for k in b if k.link_id == 'AB'}
        assert all(not k.synchronized for k in a)
        assert all(t.done() for t in sim._tasks)
    asyncio.run(run())


def test_protocol_period_uses_raw_rate():
    e = engine(raw_bits=4096, raw_rate_bps=8192)
    assert e.period_seconds == 0.5
    async def run():
        sim = SimulationController(SimulationConfig((NodeConfig('A'), NodeConfig('B')), (e.config,)))
        stats = await sim.run(0.03)
        assert stats['links']['AB']['attempted_blocks'] == 0
    asyncio.run(run())


@pytest.mark.parametrize('options', [
    {'raw_bits': 1}, {'raw_bits': 65536}, {'raw_bits': 512.0},
    {'raw_rate_bps': float('nan')}, {'raw_rate_bps': 0},
    {'sample_fraction': 0}, {'sample_fraction': 1},
    {'bit_error_probability': -0.1}, {'qber_threshold': float('inf')},
    {'estimation_margin': float('nan')}, {'privacy_margin_bits': -1},
])
def test_invalid_protocol_config(options):
    with pytest.raises(ValueError):
        ProtocolConfig(**options)
