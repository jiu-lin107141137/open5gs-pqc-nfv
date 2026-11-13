"""Server-local port namespaces and per-bundle identity restrictions."""
import json
from pathlib import Path

import pytest
from distributed_qkdn.config import load

ROOT = Path(__file__).resolve().parents[1]


def test_ports_can_repeat_on_different_servers(tmp_path):
    config = json.loads((ROOT/'distributed_qkdn/config/relay_example.json').read_text())
    for index, endpoint in enumerate([config['controller'], *config['nodes']], 10):
        endpoint.update(host='192.0.2.'+str(index), bind='0.0.0.0', port=19600, backend_port=19700,
                        server_name=endpoint['id'].lower()+'.qkdn.test')
        if 'etsi_port' in endpoint:
            endpoint.update(etsi_port=19611, etsi_backend_port=19711)
    path = tmp_path/'topology.json'
    path.write_text(json.dumps(config))
    assert len(load(path)['nodes']) == 3
    config['nodes'][0]['server'] = 'same-host'
    config['nodes'][1]['server'] = 'same-host'
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match='conflicting'):
        load(path)


def test_bundle_identity_cannot_impersonate_other_principal():
    from distributed_qkdn.common.security.identity import identity
    with pytest.raises(ValueError, match='assigned identity'):
        identity({'deployment': {'id': 'A', 'role': 'node'}}, 'controller', False)
