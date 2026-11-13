import json
import os
from types import SimpleNamespace

import pytest

from distributed_qkdn.clients.chat import load
from distributed_qkdn.clients.chat.client import KeyDeliveryError


def fake_parties(monkeypatch, faults=False):
    parties = {}
    state = {'allocations': 0}
    class Provider:
        def request(self, operation, ident=None):
            if operation == 'get':
                state['allocations'] += 1
                if faults and state['allocations'] == 2:
                    raise KeyDeliveryError('uncertain')
                return str(state['allocations']), b'x'*32
            return ident, b'x'*32
    class Party:
        def __init__(self, path, notify):
            self.name, self.notify, self.closed = path.name, notify, False
            self.keys = Provider()
            parties[self.name] = self
        def start(self): pass
        def close(self): self.closed = True
        def send(self, text):
            ident, _ = self.keys.request('get')
            peer = parties['bob' if self.name == 'alice' else 'alice']
            peer.keys.request('retrieve', ident)
            peer.notify(text)
            if faults and ident == '3': raise OSError('acknowledgment lost')
    monkeypatch.setattr(load, 'ChatParty', Party)
    return parties, state


def test_load_distinguishes_receipts_from_acknowledgments(tmp_path, monkeypatch):
    parties, state = fake_parties(monkeypatch, faults=True)
    output = tmp_path/'report.json'
    result = load.run_load(tmp_path, messages=5, output=output)
    assert result['attempted'] == state['allocations'] == 5
    assert result['acknowledged'] == 3
    assert result['received_unique'] == 4
    assert result['failed_or_uncertain'] == 2
    assert result['failures'] == {'key_service': 1, 'transport_or_protocol': 1}
    assert result['key_service_failure_reasons'] == {'key_delivery_unclassified': 1}
    assert result['confirmed_application_keys'] == 4
    assert result['confirmed_application_key_bits'] == 1024
    assert result['latency_acknowledged']['count'] == 3
    assert result['phase_latency']['etsi_get_total']['count'] == 5
    assert result['phase_latency']['etsi_retrieve_total']['count'] == 4
    assert json.loads(output.read_text()) == result
    assert os.stat(output).st_mode & 0o777 == 0o600
    assert 'load:' not in output.read_text()
    assert all(p.closed for p in parties.values())


def test_load_concurrent_delivery_and_output_refuses_overwrite(tmp_path, monkeypatch):
    parties, _ = fake_parties(monkeypatch)
    result = load.run_load(tmp_path, messages=8, concurrency=2)
    assert result['received_unique'] == result['acknowledged'] == 8
    assert result['failed_or_uncertain'] == result['duplicate_receipts'] == 0
    assert all(p.closed for p in parties.values())
    output = tmp_path/'existing.json'
    output.write_text('keep')
    with pytest.raises(FileExistsError): load.run_load(tmp_path, output=output)
    assert output.read_text() == 'keep'


def test_load_optional_resource_sampler_lifecycle(tmp_path, monkeypatch):
    fake_parties(monkeypatch)
    load.ChatParty.config = {'compose': str(tmp_path/'compose.json')}
    calls = []
    class Sampler:
        def __init__(self, compose, interval):
            assert interval == 10
        def start(self): calls.append('start')
        def finish(self):
            calls.append('finish')
            return {'sampling_failures': 0, 'samples': []}
        def close(self): calls.append('close')
    monkeypatch.setattr('distributed_qkdn.clients.chat.resources.Resources', Sampler)
    result = load.run_load(tmp_path, messages=2, sample_resources=True)
    assert result['acknowledged'] == 2
    assert result['resources']['sampling_failures'] == 0
    assert calls == ['start', 'finish', 'close']


def test_latency_empty_and_nearest_rank_percentiles():
    assert load.latency([])['p95_ms'] is None
    result = load.latency([.004, .001, .003, .002])
    assert result['p50_ms'] == 2
    assert result['p95_ms'] == 4
    assert result['mean_ms'] == 2.5


@pytest.mark.parametrize('options', [{'messages': 0}, {'concurrency': 9},
    {'message_bytes': 4097}, {'interval': float('nan')}])
def test_load_rejects_invalid_workload(options):
    with pytest.raises(ValueError): load.run_load('/unused', **options)
