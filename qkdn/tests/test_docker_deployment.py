import json
from pathlib import Path

from distributed_qkdn.config import load
from distributed_qkdn.deployment import docker_setup


def test_docker_isolation_and_preserved_channel_settings(tmp_path, monkeypatch):
    config = load(Path(__file__).resolve().parents[1]/'distributed_qkdn/config/relay_example.json')
    original = json.dumps(config, sort_keys=True)
    captured = {}

    def prepare(config, destination, days):
        captured.update(config)
        destination.mkdir()

    monkeypatch.setattr(docker_setup, 'prepare', prepare)
    root = docker_setup.generate(config, tmp_path/'deployment')
    compose = json.loads((root/'compose.json').read_text())
    assert json.dumps(config, sort_keys=True) == original
    assert captured['links'] == config['links']
    assert captured['km'] == config['km']
    assert captured['controller']['host'] == 'manager.qkdn.test'
    assert [n['host'] for n in captured['nodes']] == [
        'node-a.qkdn.test', 'node-b.qkdn.test', 'node-c.qkdn.test']
    for name in ('manager', 'node-a', 'node-b', 'node-c'):
        service = compose['services'][name]
        assert service['volumes'][1] == name+'-state:/state'
        assert service['volumes'][0].endswith(':/bundle:ro')
        assert 'network_mode' not in service
        assert 'authority' not in str(service)
        assert not service.get('privileged')
        assert service['networks']['qkdn']['aliases'] == [name+'.qkdn.test']
    assert compose['services']['manager']['ports'] == ['127.0.0.1:18767:18080']
    assert compose['services']['sae-sae-a']['profiles'] == ['clients']
    assert 'http-request set-header Host' in (root/'dashboard.conf').read_text()
    assert compose['services']['dashboard']['image'] == 'qkdn-simulation:local'
    dockerfile = (root/'Dockerfile').read_text()
    assert dockerfile.count('FROM ubuntu:24.04') == 2


def test_direct_project_has_separate_network_state_and_dashboard(tmp_path, monkeypatch):
    config = load(Path(__file__).resolve().parents[1]/'distributed_qkdn/config/direct_example.json')
    monkeypatch.setattr(docker_setup, 'prepare', lambda config, destination, days: destination.mkdir())
    root = docker_setup.generate(config, tmp_path/'direct', project='qkdn-direct', dashboard_port=18768)
    compose = json.loads((root/'compose.json').read_text())
    assert compose['name'] == 'qkdn-direct'
    assert 'node-c' not in compose['services']
    assert 'sae-sae-b' in compose['services']
    assert compose['services']['manager']['ports'] == ['127.0.0.1:18768:18080']
    assert config['saes'][1]['node'] == 'B'
    assert config['links'][0]['id'] == 'AB'
