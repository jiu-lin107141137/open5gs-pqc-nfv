import base64
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import uuid
import sys

import pytest

spec = importlib.util.spec_from_file_location('https_expiry_runner',
    Path(__file__).resolve().parents[1]/'scripts/test_docker_https_expiry.py')
module = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
try:
    spec.loader.exec_module(module)
finally:
    sys.path.pop(0)


def test_expiry_project_is_short_lived_and_guard_rejects_other_projects(tmp_path):
    from distributed_qkdn.config import load
    config = load(Path(__file__).resolve().parents[1]/'distributed_qkdn/config/expiry_example.json')
    folder = tmp_path/'bundles/manager-controller'
    folder.mkdir(parents=True)
    (folder/'deployment.json').write_text(json.dumps(config))
    compose = tmp_path/'compose.json'
    compose.write_text(json.dumps({'name': 'qkdn-expiry'}))
    assert module.validate_project(compose)['km']['key_ttl_seconds'] == 30
    compose.write_text(json.dumps({'name': 'qkdn-docker'}))
    with pytest.raises(module.TestFailure): module.validate_project(compose)


def test_https_expiry_flow_and_generation_restoration(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(module.time, 'time', lambda: clock[0])
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    ids = [str(uuid.uuid4()) for _ in range(3)]
    key = base64.b64encode(b'x'*32).decode()
    class Runner:
        paused = False
        deadline = 0
        control = []
        allocations = 0
        retrieved = []
        def wait_network(self): pass
        def checked(self, *args):
            if 'control-link' in args:
                action = args[-1]
                self.control.append(action)
                self.paused = action == 'pause'
                return SimpleNamespace(stdout='{}')
            if args[-1] == 'status':
                reports = [{'target': 'controller', 'result': {'desired_links': {
                    'AB': {'mode': 'running', 'pending': None, 'blocked': False}}}},
                    {'target': 'A', 'result': {'desired_links': {}}},
                    {'target': 'B', 'result': {'desired_links': {}}}]
                return SimpleNamespace(stdout='\n'.join(json.dumps(r) for r in reports)+'\n')
            grant = args[-1]
            expired = clock[0] > self.deadline
            return SimpleNamespace(stdout=json.dumps({'young_keys': 0 if self.paused else 2,
                'latest_key_expiry': self.deadline, 'grant': None if not grant else
                ['expired' if expired else 'ready', self.deadline, int(expired)]}))
        def sae(self, service, operation, *args):
            if operation == 'get':
                self.allocations += 1
                if self.paused:
                    assert clock[0] > self.deadline
                    return 1, {'status': 503, 'result': {'message': 'expired'}}
                self.deadline = clock[0]+25
                chosen = ids[:2] if '--number' in args else ids[2:]
                return 0, {'status': 200, 'result': {'keys': [{'key_ID': i, 'key': key} for i in chosen]}}
            ident = args[-1]
            self.retrieved.append(ident)
            if clock[0] > self.deadline:
                    return 1, {'status': 400, 'result': {'message': 'expired'}}
            return 0, {'status': 200, 'result': {'keys': [{'key_ID': ident, 'key': key}]}}
    runner = Runner()
    module.run(runner, {'controller': {'id': 'controller'}, 'km': {'key_ttl_seconds': 30}})
    assert runner.control == ['pause', 'resume', 'pause', 'resume', 'resume']
    assert not runner.paused
    assert runner.allocations == 3
    assert runner.retrieved == ids


def test_manager_status_selects_controller_from_multiple_json_lines():
    control = {'mode': 'running', 'pending': None, 'blocked': False}
    lines = [json.dumps({'target': 'A', 'result': {'desired_links': {}}}),
             json.dumps({'target': 'controller', 'result': {'desired_links': {'AB': control}}}),
             json.dumps({'target': 'B', 'result': {'desired_links': {}}})]
    assert module.manager_record('\n'.join(lines)+'\n', 'controller') == control
    with pytest.raises(module.TestFailure): module.manager_record('\n'.join(lines[1:2]*2), 'controller')
    with pytest.raises(module.TestFailure): module.manager_record(lines[0], 'controller')
