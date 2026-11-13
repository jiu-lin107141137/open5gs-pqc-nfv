"""Telemetry freshness/replay rules and local dashboard response boundaries."""
import json
import os
import urllib.error
import urllib.request

import pytest

from distributed_qkdn.manager.dashboard.server import Dashboard
from distributed_qkdn.manager.telemetry import Telemetry


def config():
    return {'nodes': [{'id': 'A'}, {'id': 'B'}], 'links': [{'id': 'AB', 'tx': 'A', 'rx': 'B'}],
            'dashboard': {'stale_after_seconds': 3, 'offline_after_seconds': 6}}


def report(boot='a'*32, seq=1):
    return {'boot': boot, 'seq': seq, 'snapshot': {'id': 'A', 'boot': boot, 'proxy_alive': True,
        'links': {'AB': {'state': 'complete', 'raw_bits': 4096, 'estimated_qber': .01, 'material': 'SECRET'}},
        'km': {'kma': {'AB': {'available': {'count': 2, 'bits': 512, 'material': 'SECRET'}}},
               'ksa': {'delivery_enabled': True, 'grants': {'ready': 1}}},
        'sae_requests': {'counts': {'enc_keys': {'requests': 1, 'successes': 1, 'keys': 1}},
                         'recent': [{'caller': 'SAE-A', 'operation': 'enc_keys', 'status': 200, 'keys': 1, 'key': 'SECRET'}]},
        'relay': {'counts': {'done': 1}, 'last': {'state': 'done', 'plan': {'tx': 'tx', 'nodes': ['A','M','B'],
            'links': ['AM','MB'], 'ids': [['id1','id2'], ['id3']], 'outputs': ['out'], 'master': 'SAE-A', 'slave': 'SAE-B', 'material': 'SECRET'}}},
        'transport': {'group': 'X25519MLKEM768', 'private_key': 'SECRET'}, 'private_key': 'SECRET'}}


def test_freshness_sequence_and_restart():
    now = [10.0]
    cache = Telemetry(config(), clock=lambda: now[0], wall=lambda: now[0])
    assert cache.snapshot()['A']['health'] == 'unknown'
    cache.receive('A', report())
    assert cache.snapshot()['A']['health'] == 'online'
    cache.receive('A', report(seq=3))
    assert cache.snapshot()['A']['sequence_gaps'] == 1
    with pytest.raises(ValueError):
        cache.receive('A', report(seq=2))
    now[0] += 3
    assert cache.snapshot()['A']['health'] == 'stale'
    now[0] += 3
    assert cache.snapshot()['A']['health'] == 'offline'
    cache.receive('A', report(boot='b'*32, seq=1))
    row = cache.snapshot()['A']
    assert row['health'] == 'online' and row['restarts'] == 1 and len(row['history']) == 1
    with pytest.raises(ValueError):
        cache.receive('A', report(seq=5))


def test_public_projection_and_history_bounds():
    cache = Telemetry(config())
    for seq in range(125):
        cache.receive('A', report(seq=seq))
    row = cache.snapshot()['A']
    assert len(row['history']) == 120 and row['history'][-1]['available_bits'] == 512
    assert 'SECRET' not in json.dumps(row)
    assert 'ids' not in row['snapshot']['relay']['last']
    row['snapshot']['links']['AB']['state'] = 'changed'
    assert cache.snapshot()['A']['snapshot']['links']['AB']['state'] == 'complete'
    with pytest.raises(ValueError):
        cache.receive('B', report())


@pytest.mark.skipif(os.environ.get('QKDN_DISTRIBUTED_INTEGRATION') != '1', reason='localhost socket permission required')
def test_dashboard_http_read_only():
    dashboard = Dashboard(lambda: {'server_time': 1, 'nodes': {}}, 0)
    dashboard.start()
    base = f'http://127.0.0.1:{dashboard.port}'
    try:
        for path in ('/', '/app.js', '/style.css', '/api/snapshot'):
            with urllib.request.urlopen(base+path, timeout=5) as response:
                assert response.status == 200
                assert response.headers['Cache-Control'] == 'no-store'
                assert 'Content-Security-Policy' in response.headers
                data = response.read()
                assert data
                if path == '/api/snapshot':
                    assert json.loads(data)['nodes'] == {}
        for request in [urllib.request.Request(base+'/api/snapshot', method='POST'),
                        urllib.request.Request(base+'/api/snapshot', headers={'Host': 'external.example'}),
                        urllib.request.Request(base+'/../config/example.json')]:
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request, timeout=5)
            assert error.value.code in (403, 404, 405)
    finally:
        dashboard.close()
