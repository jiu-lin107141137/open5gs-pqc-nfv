import base64
import importlib.util
import json
import os
import subprocess
import sys
import pytest
from pathlib import Path


spec = importlib.util.spec_from_file_location('docker_runner',
    Path(__file__).resolve().parents[1]/'scripts/test_docker_simulation.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def response(value=b'a'*32, ident='test-id'):
    return {'status': 200, 'result': {'keys': [
        {'key_ID': ident, 'key': base64.b64encode(value).decode()}]}}


def test_key_comparison_rejects_wrong_material_ids_and_lengths():
    assert runner.matching_keys(response(), response())
    assert not runner.matching_keys(response(), response(b'b'*32))
    assert not runner.matching_keys(response(), response(ident='other'))
    assert not runner.matching_keys(response(b'a'), response(b'a'))
    assert not runner.matching_keys(response(), {'status': 401})


def test_inventory_failure_codes_distinguish_expiry_and_scan_timeout():
    assert runner.TestFailure('Healthy control key changed; avoid concurrent SAE allocations.').code == 'inventory_control_changed'
    assert runner.TestFailure('Inventory recovery deadline exceeded; large pools may need --timeout 900.').code == 'inventory_recovery_timeout'


@pytest.mark.parametrize('record,expected', [
    (None, 'grant_missing_at_destination'),
    ({'state':'expired','expired':True,'pair_matches':True}, 'grant_expired_before_retrieval'),
    ({'state':'uncertain','expired':False,'pair_matches':True}, 'grant_quarantined_before_retrieval'),
    ({'state':'delivered','expired':False,'pair_matches':True}, 'grant_already_delivered'),
    ({'state':'ready','expired':False,'pair_matches':False}, 'grant_sae_pair_mismatch')])
def test_failed_retrieval_audits_only_grant_metadata(record, expected):
    from types import SimpleNamespace
    calls = []
    instance = runner.Runner.__new__(runner.Runner)
    def call(*args):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=json.dumps(record))
    instance.call = call
    assert instance.grant_failure('public-key-id') == expected
    assert len(calls) == 1 and calls[0][0] == 'exec'
    assert 'material' not in calls[0][-2]


def test_crash_helpers_quarantine_committed_reservation(tmp_path):
    from distributed_qkdn.node.km.store import Store
    database = tmp_path/'km.sqlite3'
    config = tmp_path/'deployment.json'
    config.write_text(json.dumps({'links': [{'id': 'AB', 'tx': 'A', 'rx': 'B'}]}))
    store = Store(database, 'B', {'AB': 'A'})
    store.begin_round('AB', 'test-key')
    store.ingest('AB', 'test-key', b'x'*32, {'configuration_version': 1})
    store.prepare('AB', 'test-key', 'A', store.proof('test-key'))
    store.activate('AB', 'test-key', 'A')
    store.close()

    def local(code):
        return code.replace('/bundle/deployment.json', str(config)).replace('/state/B/km.sqlite3', str(database))

    result = subprocess.run([sys.executable, '-c', local(runner.CRASH_SETUP)],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == -9
    record = json.loads(result.stdout)
    recovered = subprocess.run([sys.executable, '-c', local(runner.CRASH_VERIFY),
                                record['id'], record['transaction']],
                               capture_output=True, text=True, timeout=10)
    assert recovered.returncode == 0, recovered.stderr


@pytest.mark.parametrize('phase', ['prepare', 'forward'])
def test_relay_wrapper_crashes_only_after_remote_success(tmp_path, phase):
    spec = importlib.util.spec_from_file_location('relay_fault',
        Path(__file__).resolve().parents[1]/'scripts/docker_relay_fault.py')
    fault = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fault)
    marker = tmp_path/'marker.json'
    remote = tmp_path/'committed'
    prelude = '''
import sys, types
from pathlib import Path
module = types.ModuleType('test_stub')
class Target:
    def rpc(self, node, operation, payload):
        Path(REMOTE).write_text('committed')
        return {'ok': True}
    call = rpc
module.RelayController = module.Relay = Target
sys.modules['distributed_qkdn.manager.relay'] = module
sys.modules['distributed_qkdn.node.km.relay'] = module
deployment = types.ModuleType('test_deployment')
def main(args):
    method = 'rpc' if PHASE == 'prepare' else 'call'
    getattr(Target(), method)('C', PHASE, {'plan': {'tx': 'test-tx'}, 'tx': 'test-tx'})
deployment.main = main
sys.modules['distributed_qkdn.deployment.__main__'] = deployment
'''
    code = 'REMOTE='+repr(str(remote))+'\nPHASE='+repr(phase)+'\n'+prelude+fault.WRAPPER
    result = subprocess.run([sys.executable, '-c', code], capture_output=True,
        timeout=10, env={**os.environ, 'QKDN_TEST_PHASE': phase,
                        'QKDN_TEST_MARKER': str(marker), 'QKDN_TEST_CRASH': '1'})
    assert result.returncode == -9, result.stderr
    assert remote.read_text() == 'committed'
    assert json.loads(marker.read_text()) == {'tx': 'test-tx'}


def test_manager_cleanup_reattaches_dashboard(tmp_path):
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location('relay_fault_cleanup',
        Path(__file__).resolve().parents[1]/'scripts/docker_relay_fault.py')
    fault = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fault)
    compose = tmp_path/'compose.json'
    compose.write_text(json.dumps({'services': {'manager': {}, 'dashboard': {}}}))
    calls = []
    runner = SimpleNamespace(command=['docker', 'compose', '-f', str(compose)],
                             checked=lambda *args: calls.append(args))
    fault.restore_service(runner, 'manager')
    assert calls == [('start', 'manager'), ('up', '-d', '--no-deps', '--force-recreate', 'dashboard')]
    calls.clear()
    fault.restore_service(runner, 'node-b')
    assert calls == [('start', 'node-b')]


def test_orphan_recovery_accepts_expiry_only_with_durable_acknowledgments():
    spec = importlib.util.spec_from_file_location('orphan_check',
        Path(__file__).resolve().parents[1]/'scripts/docker_relay_fault.py')
    fault = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fault)
    for state in ('uncertain', 'expired'):
        data = {'grant_states': {state: 1}, 'grant_material_count': 0}
        assert fault.retired_orphan(data, True)
        assert not fault.retired_orphan(data, False)
        assert not fault.retired_orphan({**data, 'grant_material_count': 1}, True)
    assert not fault.retired_orphan({'grant_states': {'ready': 1}, 'grant_material_count': 0}, True)


def test_inventory_injection_quarantines_only_selected_copy(tmp_path):
    from distributed_qkdn.node.km.store import Store
    spec = importlib.util.spec_from_file_location('inventory_fault',
        Path(__file__).resolve().parents[1]/'scripts/docker_inventory_recovery.py')
    fault = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fault)
    database = tmp_path/'km.sqlite3'
    config = tmp_path/'deployment.json'
    config.write_text(json.dumps({'links': [{'id': 'AB', 'tx': 'A', 'rx': 'B'}]}))
    store = Store(database, 'B', {'AB': 'A'})
    for ident in ('target', 'control'):
        store.begin_round('AB', ident)
        store.ingest('AB', ident, b'x'*32, {})
        store.prepare('AB', ident, 'A', store.proof(ident))
        store.activate('AB', ident, 'A')
    with store.db:
        store.db.execute('UPDATE keys SET created=created-120')
    store.close()
    code = fault.INJECT.replace('/bundle/deployment.json', str(config)).replace('/state/B/km.sqlite3', str(database))
    result = subprocess.run([sys.executable, '-c', code, 'target'], capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    store = Store(database, 'B', {'AB': 'A'})
    try:
        assert store._row('target')['state'] == 'uncertain'
        assert store._row('control')['state'] == 'available'
    finally:
        store.close()
