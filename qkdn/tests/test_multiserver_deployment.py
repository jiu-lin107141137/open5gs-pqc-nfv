"""Generated deployment code/credentials work without shared runtime directories."""
import json
import os
from pathlib import Path
import socket
import shutil
import subprocess
import sys
import tarfile
import time

import pytest
from distributed_qkdn.config import load
from distributed_qkdn.deployment.bundle import prepare

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.environ.get('QKDN_DISTRIBUTED_INTEGRATION') != '1', reason='explicit PQC integration environment required')


def test_isolated_bundles_generate_relay_and_recover(tmp_path):
    config = json.loads((ROOT/'distributed_qkdn/config/relay_example.json').read_text())
    sockets = []
    try:
        for endpoint in [config['controller'], *config['nodes']]:
            endpoint['server_name'] = endpoint['id'].lower()+'.qkdn.test'
            for field in ('port', 'backend_port', *(['etsi_port','etsi_backend_port'] if 'etsi_port' in endpoint else [])):
                sock = socket.socket()
                sock.bind(('127.0.0.1',0))
                sockets.append(sock)
                endpoint[field] = sock.getsockname()[1]
    finally:
        for sock in sockets:
            sock.close()
    config['generation'] = {'enabled': True, 'target_bits': 512, 'resume_bits': 256,
        'round_interval_seconds': .05, 'poll_seconds': .1, 'retry_seconds': .1}
    config['dashboard'] = {'enabled': False}
    for link in config['links']:
        link['bb84'].update(loss_probability=0, noise_probability=0)
    path = tmp_path/'topology.json'
    path.write_text(json.dumps(config))
    output = tmp_path/'deployment'
    summary = prepare(load(path), output)
    bundles = {entry['id']: Path(entry['bundle']) for entry in summary['deployments']}
    for entry in summary['deployments']:
        bundle = Path(entry['bundle'])
        manifest = json.loads((bundle/'pki/identities.json').read_text())
        assert [p.name for p in (bundle/'pki').glob('*.key')] == [manifest[entry['id']]+'.key']
        assert not (bundle/'pki/ca.key').exists()
        assert not (bundle/'state').exists()
        with tarfile.open(entry['archive']) as archive:
            keys = [name for name in archive.getnames() if name.endswith('.key')]
            assert len(keys) == 1 and not any(name.endswith('/ca.key') for name in keys)
        assert load(bundle/'deployment.json')['deployment']['id'] == entry['id']
    with pytest.raises(FileExistsError):
        prepare(load(path), output)
    processes, logs = [], []
    def env(bundle):
        return dict(os.environ, QKDN_PYTHON=sys.executable, PYTHONPATH=str(bundle/'app'),
                    PATH=str(Path(sys.executable).parent)+os.pathsep+os.environ['PATH'])
    def command(principal, script, *args, check=True):
        return subprocess.run(['bash', str(bundles[principal]/script), *args],
            cwd=tmp_path, env=env(bundles[principal]), capture_output=True, text=True, timeout=35, check=check)
    def start(principal):
        log = (tmp_path/(principal+'.log')).open('a+')
        logs.append(log)
        process = subprocess.Popen(['bash', str(bundles[principal]/'run.sh')], cwd=tmp_path,
            env=env(bundles[principal]), stdout=log, stderr=log)
        processes.append(process)
        return process
    def ready():
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            result = command('controller', 'admin.sh', 'status', check=False)
            if result.returncode == 0:
                rows = [json.loads(line)['result'] for line in result.stdout.splitlines()]
                if all(row['km']['kma'].get(link,{}).get('available',{}).get('bits',0) >= 512
                       for row in rows[1:] for link in row['km']['kma']):
                    return rows
            time.sleep(.1)
        for log in logs:
            log.seek(0)
        pytest.fail('bundles did not become ready: '+'\n'.join(log.read() for log in logs))
    try:
        for principal in bundles:
            assert json.loads(command(principal, 'check.sh').stdout)['local_checks'] == 'passed'
        # Hostname validation is independent of certificate fingerprint identity.
        assigned_path = bundles['A']/'deployment.json'
        original = assigned_path.read_text()
        changed = json.loads(original)
        changed['nodes'][0]['server_name'] = 'wrong.qkdn.test'
        assigned_path.write_text(json.dumps(changed))
        assert command('A', 'check.sh', check=False).returncode != 0
        assigned_path.write_text(original)
        node_a = start('A')  # Node-before-controller startup is supported.
        start('B')
        start('C')
        start('controller')
        ready()
        for principal in bundles:
            evidence = json.loads(command(principal, 'check.sh', '--network').stdout)
            assert evidence['network']
            assert all(row['tls']['group'] == 'X25519MLKEM768' for row in evidence['network'])
        command('controller', 'service.sh', '--output', str(tmp_path/'manager.service'))
        unit = (tmp_path/'manager.service').read_text()
        assert 'KillMode=control-group' in unit and 'Environment="PATH=' in unit
        if shutil.which('systemd-analyze'):
            subprocess.run(['systemd-analyze', 'verify', str(tmp_path/'manager.service')],
                           check=True, capture_output=True, text=True, timeout=10)
        assert command('A', 'admin.sh', 'status', check=False).returncode != 0
        result = command('SAE-A', 'run.sh', 'get', '--peer-sae', 'SAE-C')
        master = json.loads(result.stdout)['result']
        assert len(master['keys']) == 1
        ident = master['keys'][0]['key_ID']
        slave = json.loads(command('SAE-C', 'run.sh', 'retrieve', '--peer-sae', 'SAE-A', '--key-id', ident).stdout)['result']
        assert slave == master
        command('controller', 'admin.sh', 'control-link', '--link-id', 'AB', '--action', 'pause')
        before = command('controller', 'admin.sh', 'status')
        old_boot = next(r['result']['boot'] for r in map(json.loads, before.stdout.splitlines()) if r['target']=='A')
        node_a.terminate()
        node_a.wait(timeout=20)
        start('A')
        deadline = time.monotonic()+20
        while time.monotonic() < deadline:
            result = command('controller', 'admin.sh', 'status', check=False)
            if result.returncode == 0:
                rows = [json.loads(line) for line in result.stdout.splitlines()]
                row = next(r['result'] for r in rows if r['target']=='A')
                if row['boot'] != old_boot:
                    assert row['km']['kma']['AB']['consumed']['count'] == 2
                    assert row['link_control']['AB']['mode'] == 'paused'
                    break
            time.sleep(.1)
        else:
            pytest.fail('node bundle did not recover')
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        for log in logs:
            log.close()
