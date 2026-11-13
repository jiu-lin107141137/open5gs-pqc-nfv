"""Watermarks, capacity gates, link modes, and offline backoff."""
from types import SimpleNamespace
import threading

import pytest
from distributed_qkdn.config.generation import settings
from distributed_qkdn.manager.generation import GenerationWorker


def worker():
    cfg = settings({'target_bits': 512, 'resume_bits': 256})
    pools = {'A': {'available_bits': 0, 'used_bits': 0, 'capacity_bits': 1024},
             'B': {'available_bits': 0, 'used_bits': 0, 'capacity_bits': 1024}}
    control = SimpleNamespace(record={'pending': None, 'blocked': False, 'mode': 'running',
                                      'parameters': {'output_bits': 256}}, link={'tx': 'A', 'rx': 'B'})
    manager = SimpleNamespace(command_pending={'AB': threading.Event()},
        controller_round_locks={'AB': threading.Lock()}, stopped=threading.Event(),
        controller_controls={'AB': control})
    class Client:
        def __init__(self, name):
            self.name = name
        def request(self, *args):
            return dict(pools[self.name])
        def shutdown(self):
            pass
    manager.make_client = Client
    def run(ident):
        for p in pools.values():
            p['available_bits'] += 256
            p['used_bits'] += 256
        return {'state': 'complete', 'kma_state': 'available', 'configuration_version': 1, 'output_bits': 256}
    manager.run_round_locked = run
    return GenerationWorker('AB', manager, cfg), pools, control


def test_target_hysteresis_and_refill():
    w, pools, _ = worker()
    w.step()
    w.step()
    w.step()
    assert w.status()['completed'] == 2 and w.status()['state'] == 'target_reached'
    for p in pools.values():
        p['available_bits'] = p['used_bits'] = 256
    w.step()
    assert w.status()['completed'] == 3
    assert w.status()['generated_bits'] == 768
    assert all(p['available_bits'] == 512 for p in pools.values())


def test_capacity_accounts_for_uncertain_and_reserved_keys():
    w, pools, _ = worker()
    pools['B']['used_bits'] = 1024
    w.step()
    assert w.status()['state'] == 'pool_full' and w.status()['attempts'] == 0
    pools['B']['used_bits'] = 0
    w.step()
    assert w.status()['completed'] == 1


@pytest.mark.parametrize('mode', ['paused', 'stopped'])
def test_modes_and_pending_agreement(mode):
    w, _, control = worker()
    control.record['mode'] = mode
    w.step()
    assert w.status()['state'] == mode and w.status()['attempts'] == 0
    control.record.update(mode='running', pending={'version': 2})
    w.step()
    assert w.status()['state'] == 'agreement_pending'


def test_offline_retry_and_shutdown():
    w, _, _ = worker()
    calls = []
    def offline(*args):
        calls.append(1)
        w.service.stopped.set()
        raise ConnectionError('offline')
    w.service.make_client = offline
    w.thread.start()
    w.thread.join(timeout=2)
    assert not w.thread.is_alive() and len(calls) == 1
    assert w.status()['state'] == 'shutdown'


def test_configuration():
    for value in [{'enabled': 1}, {'target_bits': 256, 'resume_bits': 512}, {'poll_seconds': 0}, {'retry_seconds': float('nan')}]:
        with pytest.raises(ValueError):
            settings(value)
