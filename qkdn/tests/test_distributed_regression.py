import importlib.util
import json
from pathlib import Path
import subprocess
import io
from types import SimpleNamespace
import pytest


spec = importlib.util.spec_from_file_location('regression_runner',
    Path(__file__).resolve().parents[1]/'scripts/test_distributed_regression.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def test_plan_is_sequential_and_direct_is_opt_in(tmp_path):
    steps = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report')
    assert len(steps) == 9
    assert len({name for name, _ in steps}) == 9
    assert all('direct_delivery' not in name for name, _ in steps)
    assert '--persistent-sae' in steps[-1][1]
    direct = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report',
                         direct=tmp_path/'direct.json')
    assert direct[-1][0] == 'direct_delivery_recovery'
    assert '--direct-recovery' in direct[-1][1]
    expiry = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report', expiry=True)
    assert len(expiry) == 10 and expiry[-1][0] == 'isolated_km_expiry'
    https = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report',
                        https_expiry=tmp_path/'expiry.json')
    assert len(https) == 10 and https[-1][0] == 'sae_https_expiry'
    assert https[-1][1][-1] == str(tmp_path/'expiry.json')
    all_steps = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report',
        direct=tmp_path/'direct.json', expiry=True, https_expiry=tmp_path/'expiry.json')
    assert len(all_steps) == 12
    assert [name for name, _ in all_steps[-3:]] == [
        'isolated_km_expiry', 'sae_https_expiry', 'direct_delivery_recovery']
    relay_expiry = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report',
                              relay_expiry=tmp_path/'relay-expiry.json')
    assert len(relay_expiry) == 10
    assert relay_expiry[-1][0] == 'relay_forwarding_expiry'
    assert relay_expiry[-1][1][-1] == str(tmp_path/'relay-expiry.json')
    expanded = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report',
        expiry=True, https_expiry=tmp_path/'expiry.json', relay_expiry=tmp_path/'relay-expiry.json')
    assert len(expanded) == 12
    controller = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report',
                             controller_restart=True)
    assert len(controller) == 10
    assert controller[-1][0] == 'chat_controller_restart'
    assert 'check-controller-restart' in controller[-1][1]
    assert '--persistent-sae' in controller[-1][1]
    full = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report', expiry=True,
        https_expiry=tmp_path/'expiry.json', relay_expiry=tmp_path/'relay-expiry.json', controller_restart=True)
    assert len(full) == 13
    channel = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report', channel_update=True)
    assert len(channel) == 10 and channel[-1][0] == 'chat_channel_update'
    assert 'check-channel-update' in channel[-1][1] and '--persistent-sae' in channel[-1][1]
    combined = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report', expiry=True,
        https_expiry=tmp_path/'expiry.json', relay_expiry=tmp_path/'relay-expiry.json',
        controller_restart=True, channel_update=True)
    assert len(combined) == 14
    recovery = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report', config_recovery=True)
    assert len(recovery) == 10 and recovery[-1][0] == 'channel_configuration_recovery'
    assert recovery[-1][1][-1] == str(tmp_path/'compose.json')
    expanded = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report', expiry=True,
        https_expiry=tmp_path/'expiry.json', relay_expiry=tmp_path/'relay-expiry.json',
        controller_restart=True, channel_update=True, config_recovery=True)
    assert len(expanded) == 15
    mesh = runner.plan(tmp_path/'compose.json', tmp_path/'chat', tmp_path/'report', expiry=True,
        https_expiry=tmp_path/'expiry.json', relay_expiry=tmp_path/'relay-expiry.json',
        controller_restart=True, channel_update=True, config_recovery=True, mesh=tmp_path/'mesh.json')
    assert len(mesh) == 16
    assert mesh[-1][0] == 'eight_node_alternate_route'
    assert mesh[-1][1][-2:] == ['--compose', str(tmp_path/'mesh.json')]


def test_execute_discards_child_output(monkeypatch):
    class Process:
        returncode = None
        stderr = io.BytesIO(b'private error text\nDIAGNOSTIC: relay_no_paired_route\n')
        def wait(self, timeout):
            self.returncode = 1
            return 1
        def poll(self): return self.returncode
    def launch(command, **kwargs):
        assert kwargs['stdout'] == subprocess.DEVNULL and kwargs['stderr'] == subprocess.PIPE
        assert kwargs['start_new_session'] is True
        return Process()
    monkeypatch.setattr(runner.subprocess, 'Popen', launch)
    status, code, elapsed, diagnostic = runner.execute(['test'], 60)
    assert status == 'failed' and code == 1 and elapsed >= 0
    assert diagnostic == 'relay_no_paired_route'


def test_suite_stops_on_failure_and_saves_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'ROOT', tmp_path)
    compose = tmp_path/'compose.json'
    compose.write_text(json.dumps({'name':'test-project','services':{'manager':{},'node-a':{}}}))
    bundle = tmp_path/'chat'
    for name in ('alice', 'bob'):
        (bundle/name).mkdir(parents=True)
        (bundle/name/'chat.json').write_text(json.dumps({'compose': str(compose)}))
    monkeypatch.setattr(runner, 'snapshot', lambda path: {
        'compose': str(path), 'project': 'test-project', 'running': ['manager', 'node-a']})
    cleanup = []
    monkeypatch.setattr(runner, 'restore', lambda project: cleanup.append(project) or 'restored_start_requested')
    calls = []
    def execute(command, timeout):
        calls.append(command)
        return ('passed', 0, 1, None) if len(calls) == 1 else ('failed', 1, 2, 'relay_no_paired_route')
    monkeypatch.setattr(runner, 'execute', execute)
    output = tmp_path/'report'
    monkeypatch.setattr('sys.argv', ['regression', '--compose', str(compose),
        '--bundle', str(bundle), '--output', str(output)])
    assert runner.main() == 1
    report = json.loads((output/'summary.json').read_text())
    assert report['status'] == 'failed'
    assert [s['status'] for s in report['steps']] == ['passed', 'failed']+['not_run']*7
    assert len(calls) == len(cleanup)+1 == 2
    assert report['cleanup'][0]['status'] == 'restored_start_requested'
    assert report['steps'][1]['diagnostic'] == 'relay_no_paired_route'
    assert set(p.name for p in output.iterdir()) == {'summary.json'}


def project(tmp_path):
    compose=tmp_path/'compose.json'
    compose.write_text(json.dumps({'name':'qkdn-test','services':{
        'manager':{},'node-a':{},'dashboard':{},'sae-sae-a':{'profiles':['clients']}}}))
    return compose


def test_preflight_names_stopped_services_and_exact_start_command(tmp_path,monkeypatch):
    compose=project(tmp_path)
    calls=[]
    def docker(args,**kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0,stdout='',stderr='')
    monkeypatch.setattr(runner.subprocess,'run',docker)
    with pytest.raises(runner.PreflightError) as error: runner.snapshot(compose)
    message=str(error.value)
    assert 'qkdn-test' in message and 'dashboard, manager, node-a' in message
    assert 'sudo docker compose -f' in message and '--start-required' in message
    assert not any('up' in args for args in calls)


def test_explicit_start_uses_existing_images_and_only_service_roles(tmp_path,monkeypatch):
    compose=project(tmp_path)
    calls=[]
    started=False
    def docker(args,**kwargs):
        nonlocal started
        calls.append(args)
        if 'up' in args: started=True
        stdout='manager\nnode-a\ndashboard\n' if started and 'compose' in args and 'ps' in args else ''
        return SimpleNamespace(returncode=0,stdout=stdout,stderr='')
    monkeypatch.setattr(runner.subprocess,'run',docker)
    result=runner.snapshot(compose,start_required=True)
    startup=[args for args in calls if 'up' in args]
    assert len(startup)==1 and startup[0][-3:]==['manager','node-a','dashboard']
    assert '--no-build' in startup[0] and startup[0][startup[0].index('--pull')+1]=='never'
    assert 'sae-sae-a' not in startup[0]
    assert result['started_services']==['dashboard','manager','node-a']


def test_active_oneoff_blocks_explicit_start_and_no_raw_errors_are_exposed(tmp_path,monkeypatch):
    compose=project(tmp_path)
    calls=[]
    def docker(args,**kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0,stdout='private-container-id',stderr='SECRET')
    monkeypatch.setattr(runner.subprocess,'run',docker)
    with pytest.raises(runner.PreflightError,match='qkdn-test.*one-off') as error:
        runner.snapshot(compose,start_required=True)
    assert 'private-container-id' not in str(error.value) and 'SECRET' not in str(error.value)
    assert not any('up' in args for args in calls)


@pytest.mark.parametrize('flag,path_flag', [
    ('--include-https-expiry','--expiry-compose'), ('--include-mesh','--mesh-compose')])
def test_all_selected_projects_validated_before_startup(tmp_path,monkeypatch,flag,path_flag):
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    compose=project(tmp_path)
    expiry=tmp_path/'wrong-expiry.json'
    expiry.write_text(compose.read_text())
    bundle=tmp_path/'chat'
    for name in ('alice','bob'):
        (bundle/name).mkdir(parents=True)
        (bundle/name/'chat.json').write_text(json.dumps({'compose':str(compose)}))
    calls=[]
    monkeypatch.setattr(runner,'snapshot',lambda *args:calls.append(args))
    monkeypatch.setattr('sys.argv',['regression','--start-required','--compose',str(compose),
        '--bundle',str(bundle),flag,path_flag,str(expiry)])
    assert runner.main()==1
    assert calls==[]
