"""BB84 invariants with independent endpoints and real reconstruction workers."""
import random
import threading

import pytest

from distributed_qkdn.node.quantum.bb84 import LinkSession, QuantumWorker, parameters
from distributed_qkdn.node.quantum.worker import measure


class LocalClient:
    def __init__(self, receiver):
        self.receiver = receiver

    def request(self, destination, rp, operation, payload):
        return self.receiver.handle(operation, payload)

    def shutdown(self):
        pass


def pair(options=None):
    link = {'id': 'AB', 'tx': 'A', 'rx': 'B', 'bb84': options or {}}
    rx = LinkSession('B', link, None, threading.Event())
    tx = LinkSession('A', link, lambda _: LocalClient(rx), threading.Event())
    return tx, rx


def test_independent_derivation_and_replay():
    tx, rx = pair()
    session = 'a'*32
    rx.arm(session)
    try:
        assert tx.run_tx(session)['state'] == 'complete'
        assert tx.candidates[session] == rx.candidates[session]
        assert len(tx.candidates[session]) == 32
        assert not {'key', 'bits', 'bases', 'seed', 'confirmation'} & set(rx.snapshot())
        with pytest.raises(ValueError):
            rx.handle('prepare', {'session': session, 'bits': [], 'bases': []})
        with pytest.raises(ValueError):
            rx.arm(session)
    finally:
        rx.close()


@pytest.mark.parametrize('options,reason', [({'loss_probability': 1}, 'peer_abort'),
    ({'noise_probability': 1}, 'qber'), ({'loss_probability': .99}, 'insufficient_entropy_budget')])
def test_channel_abort(options, reason):
    tx, rx = pair(options)
    rx.arm('b'*32)
    try:
        assert tx.run_tx('b'*32)['state'] == 'aborted'
        assert not tx.candidates and not rx.candidates
    finally:
        rx.close()


@pytest.mark.parametrize('options', [{'noise_probability':1}, {'loss_probability':1}])
def test_abort_preserves_public_channel_measurements(options):
    tx,rx=pair(options)
    session='c'*32
    rx.arm(session)
    try:
        result=tx.run_tx(session)
        assert result['state']=='aborted'
        if 'noise_probability' in options:
            assert result['reason']=='qber'
            assert result['estimated_qber']>tx.p['qber_threshold']
            assert result['estimated_qber']==rx.snapshot()['estimated_qber']
            assert result['sample_bits']>0
        else:
            assert result['detected_bits']==0
            assert result['reason']=='insufficient_sifted_bits'
        assert not tx.candidates and not rx.candidates
    finally:
        rx.close()


def test_worker_measurement_order_and_once():
    worker = QuantumWorker('session', 128)
    try:
        result = worker.call({'op': 'measure', 'session': 'session', 'bits': [0]*128,
                              'bases': [0]*128, 'channel': parameters({})})
        assert len(result['outcomes']) == 128
        with pytest.raises(ValueError):
            worker.call({'op': 'measure', 'session': 'session', 'bits': [0]*128,
                         'bases': [0]*128, 'channel': parameters({})})
    finally:
        worker.close()


def test_channel_physics():
    p = parameters({})
    rng = random.Random(42)
    assert all(bit == 0 for _, _, bit in measure([0]*100, [0]*100, [0]*100, p, rng))
    mismatch = measure([0]*1000, [0]*1000, [1]*1000, p, rng)
    assert 400 < sum(bit for _, _, bit in mismatch) < 600
    for model, target in [('bit_flip', 0), ('phase_flip', 1)]:
        p.update(noise_probability=1, noise_model=model)
        assert all(bit == 1 for _, _, bit in measure([0]*100, [target]*100, [target]*100, p, rng))


def test_link_isolation_and_wrong_session():
    tx1, rx1 = pair()
    tx2, rx2 = pair({'loss_probability': 1})
    rx1.arm('c'*32)
    rx2.arm('d'*32)
    with pytest.raises(ValueError):
        rx1.handle('reserve', {'session': 'd'*32})
    results = {}
    threads = [threading.Thread(target=lambda: results.update(a=tx1.run_tx('c'*32))),
               threading.Thread(target=lambda: results.update(b=tx2.run_tx('d'*32)))]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
            assert not thread.is_alive()
        assert results['a']['state'] == 'complete' and results['b']['state'] == 'aborted'
        assert not tx2.candidates and len(tx1.candidates) == 1
    finally:
        rx1.close()
        rx2.close()


def test_premature_disclosure_and_worker_expiry():
    _, rx = pair()
    rx.arm('e'*32)
    try:
        with pytest.raises(ValueError, match='transition'):
            rx.handle('sift', {'session': 'e'*32, 'bases': [0]*4096})
        rx.handle('reserve', {'session': 'e'*32})
        worker = rx.state['worker'].process
        rx.state['deadline'] = 0
        rx.expire()
        assert worker.poll() is not None
        assert rx.snapshot()['state'] == 'aborted'
        assert not rx.candidates
    finally:
        rx.close()


def test_verification_failure_discards_round():
    tx, rx = pair()
    class TamperedClient(LocalClient):
        def request(self, destination, rp, operation, payload):
            if operation == 'reconcile':
                payload['tag'] = '0'*32
            return super().request(destination, rp, operation, payload)
    tx.client_factory = lambda _: TamperedClient(rx)
    rx.arm('f'*32)
    try:
        assert tx.run_tx('f'*32)['state'] == 'aborted'
        assert not tx.candidates and not rx.candidates
        assert 'bits' not in rx.state
    finally:
        rx.close()


def test_channel_configuration_validation():
    for invalid in [{'noise_probability': float('nan')}, {'loss_probability': -1},
                    {'output_bits': 7}, {'raw_rate_bps': 1}, {'noise_model': 'unknown'}]:
        with pytest.raises(ValueError):
            parameters(invalid)
