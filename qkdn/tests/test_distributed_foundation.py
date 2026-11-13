"""Actual subprocess and proxy checks for the distributed foundation."""
import json
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest
from distributed_qkdn.config import load

ROOT = Path(__file__).resolve().parents[1]


def deployment(tmp_path):
    config = json.loads((ROOT / 'distributed_qkdn/config/example.json').read_text())
    config['generation'] = {'enabled': False}
    config['dashboard'] = {'enabled': False}
    config['pki'] = str(tmp_path / 'pki')
    sockets = []
    try:
        for endpoint in [config['controller'], *config['nodes']]:
            for field in ('port', 'backend_port', *(['etsi_port', 'etsi_backend_port'] if 'etsi_port' in endpoint else [])):
                sock = socket.socket()
                sock.bind(('127.0.0.1', 0))
                sockets.append(sock)
                endpoint[field] = sock.getsockname()[1]
    finally:
        for sock in sockets:
            sock.close()
    path = tmp_path / 'deployment.json'
    path.write_text(json.dumps(config))
    return path, config


def test_configuration(tmp_path):
    path, config = deployment(tmp_path)
    assert load(path)['nodes'][0]['id'] == 'A'
    config['nodes'][0]['port'] = config['controller']['port']
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match='conflicting'):
        load(path)


@pytest.mark.skipif(os.environ.get('QKDN_DISTRIBUTED_INTEGRATION') != '1', reason='explicit PQC environment required')
def test_processes_pqc_proxies_and_restart(tmp_path):
    path, config = deployment(tmp_path)
    config['links'] += [
        {'id': 'AB-loss', 'tx': 'A', 'rx': 'B', 'bb84': {'loss_probability': 1}},
        {'id': 'AB-noise', 'tx': 'A', 'rx': 'B', 'bb84': {'noise_probability': 1}}]
    path.write_text(json.dumps(config))
    env = dict(os.environ)
    env['OPENSSL_CONF'] = str(ROOT / 'distributed_qkdn/config/openssl.cnf')
    def command(args):
        action, *rest = args
        if action == 'controller':
            return [sys.executable, '-m', 'distributed_qkdn.manager', *rest]
        if action == 'node':
            return [sys.executable, '-m', 'distributed_qkdn.node', *rest]
        if action in ('init-pki', 'add-sae-identities'):
            return [sys.executable, '-m', 'distributed_qkdn.utils', action, *rest]
        if action.startswith('sae-'):
            return [sys.executable, '-m', 'distributed_qkdn.clients.sae', action[4:], *rest]
        return [sys.executable, '-m', 'distributed_qkdn.manager', action, *rest]

    common = ['--config', str(path), '--state-dir', str(tmp_path / 'state')]
    def cli(*args, check=True):
        return subprocess.run(command(args) + common, env=env, cwd=ROOT,
                              capture_output=True, text=True, timeout=15, check=check)
    # Upgrade an existing node-only PKI, as used by previous stages.
    original_saes = config.pop('saes')
    path.write_text(json.dumps(config))
    cli('init-pki')
    manifest_path = Path(config['pki'])/'identities.json'
    original_manifest = json.loads(manifest_path.read_text())
    config['saes'] = original_saes
    path.write_text(json.dumps(config))
    cli('add-sae-identities')
    upgraded = json.loads(manifest_path.read_text())
    assert all(upgraded[name] == stem for name, stem in original_manifest.items())
    assert {'SAE-A', 'SAE-B'} <= set(upgraded)
    cli('add-sae-identities')  # Safe no-op when already provisioned.

    processes, logs = [], []
    def start(*args):
        log = (tmp_path / ('process-%s.log' % len(logs))).open('w+')
        logs.append(log)
        process = subprocess.Popen(command(args) + common, env=env, cwd=ROOT, stdout=log, stderr=log)
        processes.append(process)
        return process
    def status():
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = cli('status', check=False)
            if result.returncode == 0:
                rows = [json.loads(line) for line in result.stdout.splitlines()]
                if len(rows[0]['result']['reports']) == 2:
                    return rows
            time.sleep(.2)
        for log in logs:
            log.seek(0)
        pytest.fail('services not ready: ' + '\n'.join(log.read() for log in logs))
    try:
        controller = start('controller')
        a = start('node', '--node-id', 'A')
        b = start('node', '--node-id', 'B')
        rows = status()
        old_boot = rows[1]['result']['boot']
        assert rows[1]['result']['roles'] == ['KMA', 'KSA', 'KM control']
        assert all(row['tls']['group'] == 'X25519MLKEM768' for row in rows)
        assert all(row['tls']['peer_signature'] == 'ML-DSA-65' for row in rows)
        assert json.loads(cli('ping', '--node-id', 'A', '--peer', 'B').stdout)['result']['id'] == 'B'
        round_result = json.loads(cli('run-link', '--link-id', 'AB').stdout)['result']
        assert round_result['state'] == 'complete'
        assert round_result['output_bits'] == 256
        after_round = status()
        assert after_round[1]['result']['links']['AB']['key_id'] == after_round[2]['result']['links']['AB']['key_id']
        assert after_round[1]['result']['links']['AB']['candidate_count'] == 0
        assert after_round[1]['result']['km']['kma']['AB']['available']['count'] == 1
        assert after_round[2]['result']['links']['AB']['candidate_count'] == 0
        assert after_round[2]['result']['km']['kma']['AB']['available']['count'] == 1
        assert after_round[2]['result']['links']['AB']['state'] == 'complete'
        with ThreadPoolExecutor(max_workers=2) as executor:
            failed = list(executor.map(lambda link: json.loads(cli('run-link', '--link-id', link).stdout)['result'],
                                       ['AB-loss', 'AB-noise']))
        assert all(result['state'] == 'aborted' and result['candidate_count'] == 0 for result in failed)
        after_failures = status()
        assert after_failures[2]['result']['links']['AB']['state'] == 'complete'
        # X noise flips Z-basis outcomes; X-basis outcomes are unchanged.
        assert after_failures[2]['result']['links']['AB-noise']['estimated_qber'] > .11
        assert after_failures[2]['result']['links']['AB-loss']['detected_bits'] == 0
        paused = json.loads(cli('control-link', '--link-id', 'AB', '--action', 'pause').stdout)['result']
        assert paused['mode'] == 'paused'
        assert cli('run-link', '--link-id', 'AB', check=False).returncode != 0
        cli('control-link', '--link-id', 'AB', '--action', 'configure', '--parameters', '{"loss_probability":1}')
        cli('control-link', '--link-id', 'AB', '--action', 'resume')
        changed = json.loads(cli('run-link', '--link-id', 'AB').stdout)['result']
        assert changed['state'] == 'aborted' and changed['configuration_version'] == 4
        assert status()[2]['result']['links']['AB']['detected_bits'] == 0
        cli('control-link', '--link-id', 'AB', '--action', 'configure', '--parameters', '{"loss_probability":0}')
        restored = json.loads(cli('run-link', '--link-id', 'AB').stdout)['result']
        assert restored['state'] == 'complete' and restored['configuration_version'] == 5
        cli('control-link', '--link-id', 'AB', '--action', 'stop')
        assert cli('run-link', '--link-id', 'AB', check=False).returncode != 0
        cli('control-link', '--link-id', 'AB', '--action', 'establish')
        a.terminate()
        a.wait(timeout=8)
        assert controller.poll() is None and b.poll() is None
        start('node', '--node-id', 'A')
        restarted = status()
        assert restarted[1]['result']['boot'] != old_boot
        assert restarted[1]['result']['km']['kma']['AB']['available']['count'] == 2
        assert restarted[1]['result']['link_control']['AB']['version'] == 7
        assert restarted[1]['result']['link_control']['AB']['mode'] == 'running'
        sae_status = json.loads(cli('sae-status', '--sae-id', 'SAE-A', '--peer-sae', 'SAE-B').stdout)
        assert sae_status['status'] == 200 and sae_status['result']['stored_key_count'] == 2
        assert sae_status['tls']['group'] == 'X25519MLKEM768'
        existing_output = tmp_path/'existing.json'
        existing_output.write_text('keep')
        conflict = cli('sae-get', '--sae-id', 'SAE-A', '--peer-sae', 'SAE-B', '--output', str(existing_output), check=False)
        assert conflict.returncode != 0 and existing_output.read_text() == 'keep'
        assert json.loads(cli('sae-status', '--sae-id', 'SAE-A', '--peer-sae', 'SAE-B').stdout)['result']['stored_key_count'] == 2
        source_keys = json.loads(cli('sae-get', '--sae-id', 'SAE-A', '--peer-sae', 'SAE-B', '--number', '2').stdout)['result']['keys']
        assert len(source_keys) == 2
        assert status()[2]['result']['km']['ksa']['grants']['ready'] == 2
        b.terminate()
        b.wait(timeout=8)
        start('node', '--node-id', 'B')
        status()
        key_args = [item for key in source_keys for item in ('--key-id', key['key_ID'])]
        delivered = json.loads(cli('sae-retrieve', '--sae-id', 'SAE-B', '--peer-sae', 'SAE-A', *key_args).stdout)
        assert delivered['status'] == 200 and delivered['result']['keys'] == source_keys
        duplicate = cli('sae-retrieve', '--sae-id', 'SAE-B', '--peer-sae', 'SAE-A', *key_args, check=False)
        assert duplicate.returncode != 0 and json.loads(duplicate.stdout)['status'] == 400
        depleted = cli('sae-get', '--sae-id', 'SAE-A', '--peer-sae', 'SAE-B', check=False)
        assert depleted.returncode != 0 and json.loads(depleted.stdout)['status'] == 503
        after_delivery = status()
        assert after_delivery[1]['result']['km']['kma']['AB']['consumed']['count'] == 2
        assert after_delivery[2]['result']['km']['kma']['AB']['consumed']['count'] == 2
        assert after_delivery[2]['result']['sae_requests']['counts']['dec_keys']['requests'] == 2
        # Node identities cannot access the SAE-only HTTPS listener.
        wrong_listener = ('from distributed_qkdn.config import load; '
                          'from distributed_qkdn.common.security.identity import identity; '
                          'from distributed_qkdn.clients.sae.client import request; '
                          f'c=load({str(path)!r}); '
                          'request(identity(c,"A",False),c["nodes"][0],"GET","/api/v1/keys/SAE-B/status")')
        wrong = subprocess.run([sys.executable, '-c', wrong_listener], env=env, cwd=ROOT,
                               capture_output=True, text=True, timeout=15)
        assert wrong.returncode != 0
        # A node certificate cannot issue controller-only commands.
        code = ('from distributed_qkdn.config import load; '
                'from distributed_qkdn.common.transport import Client; from distributed_qkdn.common.security.identity import identity; '
                f'c=load({str(path)!r}); '
                'client=Client("A",identity(c,"A",False),c["nodes"][1]); '
                'client.request("B","deployment","status",{})')
        denied = subprocess.run([sys.executable, '-c', code], env=env, cwd=ROOT,
                                capture_output=True, text=True, timeout=15)
        assert denied.returncode != 0 and 'request_rejected' in denied.stderr
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        for log in logs:
            log.close()


@pytest.mark.skipif(os.environ.get('QKDN_DISTRIBUTED_INTEGRATION') != '1', reason='explicit PQC environment required')
def test_continuous_generation_and_refill(tmp_path):
    path, config = deployment(tmp_path)
    config['generation'] = {'enabled': True, 'target_bits': 512, 'resume_bits': 256,
                            'round_interval_seconds': .05, 'poll_seconds': .1, 'retry_seconds': .1}
    path.write_text(json.dumps(config))
    env = dict(os.environ, OPENSSL_CONF=str(ROOT/'distributed_qkdn/config/openssl.cnf'))
    common = ['--config', str(path), '--state-dir', str(tmp_path/'runtime')]
    processes, logs = [], []
    def cli(module, *args, check=True):
        return subprocess.run([sys.executable, '-m', module, *args, *common], env=env,
                              cwd=ROOT, capture_output=True, text=True, timeout=25, check=check)
    def start(module, *args):
        log = (tmp_path/('generation-%d.log' % len(logs))).open('w+')
        logs.append(log)
        p = subprocess.Popen([sys.executable, '-m', module, *args, *common], cwd=ROOT, env=env, stdout=log, stderr=log)
        processes.append(p)
        return p
    def wait_status(predicate, timeout=20):
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            result = cli('distributed_qkdn.manager', 'status', check=False)
            if result.returncode == 0:
                rows = [json.loads(line)['result'] for line in result.stdout.splitlines()]
                if predicate(rows):
                    return rows
            time.sleep(.1)
        for log in logs:
            log.seek(0)
        pytest.fail('generation condition not reached: '+'\n'.join(log.read() for log in logs))
    try:
        cli('distributed_qkdn.utils', 'init-pki')
        manager = start('distributed_qkdn.manager')  # Manager tolerates absent nodes.
        time.sleep(.2)
        start('distributed_qkdn.node', '--node-id', 'A')
        start('distributed_qkdn.node', '--node-id', 'B')
        def full(rows):
            return rows[0]['generation']['links']['AB']['state'] == 'target_reached' and all(r['km']['kma']['AB'].get('available', {}).get('bits') == 512 for r in rows[1:])
        rows = wait_status(full)
        assert rows[0]['generation']['links']['AB']['completed'] == 2
        cli('distributed_qkdn.clients.sae', 'get', '--sae-id', 'SAE-A', '--peer-sae', 'SAE-B')
        rows = wait_status(lambda r: full(r) and r[0]['generation']['links']['AB']['completed'] == 3)
        cli('distributed_qkdn.manager', 'control-link', '--link-id', 'AB', '--action', 'pause')
        cli('distributed_qkdn.clients.sae', 'get', '--sae-id', 'SAE-A', '--peer-sae', 'SAE-B')
        rows = wait_status(lambda r: r[0]['generation']['links']['AB']['state'] == 'paused')
        completed = rows[0]['generation']['links']['AB']['completed']
        time.sleep(.3)
        rows = wait_status(lambda r: r[0]['generation']['links']['AB']['state'] == 'paused')
        assert rows[0]['generation']['links']['AB']['completed'] == completed
        assert rows[1]['km']['kma']['AB']['available']['bits'] == 256
        cli('distributed_qkdn.manager', 'control-link', '--link-id', 'AB', '--action', 'resume')
        wait_status(lambda r: full(r) and r[0]['generation']['links']['AB']['completed'] == 4)
        manager.terminate()
        manager.wait(timeout=20)
        start('distributed_qkdn.manager')
        rows = wait_status(full)
        assert rows[0]['generation']['links']['AB']['attempts'] == 0
    finally:
        for p in reversed(processes):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        for log in logs:
            log.close()


@pytest.mark.skipif(os.environ.get('QKDN_DISTRIBUTED_INTEGRATION') != '1', reason='explicit PQC environment required')
def test_three_node_relay_over_pqc_haproxy(tmp_path):
    path, config = deployment(tmp_path)
    occupied = {e[f] for e in [config['controller'], *config['nodes']] for f in ('port','backend_port', 'etsi_port','etsi_backend_port') if f in e}
    def port():
        while True:
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                candidate = sock.getsockname()[1]
            if candidate not in occupied:
                occupied.add(candidate)
                return candidate
    config['nodes'].append({'id': 'C', 'bind': '127.0.0.1', 'host': '127.0.0.1',
        'port': port(), 'backend_port': port(), 'server_name': 'gateway.local',
        'etsi_port': port(), 'etsi_backend_port': port()})
    config['links'].append({'id': 'BC', 'tx': 'B', 'rx': 'C'})
    config['saes'] = [{'id': 'SAE-A', 'node': 'A', 'peers': ['SAE-C']},
                      {'id': 'SAE-C', 'node': 'C', 'peers': ['SAE-A']}]
    config['dashboard'] = {'enabled': True, 'port': port(), 'telemetry_interval_seconds': .2,
                           'stale_after_seconds': .8, 'offline_after_seconds': 1.5}
    path.write_text(json.dumps(config))
    env = dict(os.environ, OPENSSL_CONF=str(ROOT/'distributed_qkdn/config/openssl.cnf'))
    common = ['--config', str(path), '--state-dir', str(tmp_path/'runtime')]
    processes, logs = [], []
    def cli(module, *args, check=True):
        return subprocess.run([sys.executable, '-m', module, *args, *common], env=env,
                              cwd=ROOT, capture_output=True, text=True, timeout=30, check=check)
    def start(module, *args):
        log = (tmp_path/('relay-%d.log' % len(logs))).open('w+')
        logs.append(log)
        p = subprocess.Popen([sys.executable, '-m', module, *args, *common], cwd=ROOT, env=env, stdout=log, stderr=log)
        processes.append(p)
        return p
    def ready():
        deadline = time.monotonic()+20
        while time.monotonic() < deadline:
            result = cli('distributed_qkdn.manager', 'status', check=False)
            if result.returncode == 0:
                return [json.loads(line)['result'] for line in result.stdout.splitlines()]
            time.sleep(.1)
        pytest.fail('relay services unavailable')
    try:
        cli('distributed_qkdn.utils', 'init-pki')
        start('distributed_qkdn.manager')
        node_processes = {}
        for node in 'ABC':
            node_processes[node] = start('distributed_qkdn.node', '--node-id', node)
        ready()
        for link, rounds in [('AB', 2), ('BC', 1)]:
            for _ in range(rounds):
                result = cli('distributed_qkdn.manager', 'run-link', '--link-id', link)
                assert json.loads(result.stdout)['result']['kma_state'] == 'available'
        response = json.loads(cli('distributed_qkdn.clients.sae', 'get', '--sae-id', 'SAE-A', '--peer-sae', 'SAE-C').stdout)
        assert response['status'] == 200 and response['tls']['group'] == 'X25519MLKEM768'
        ident = response['result']['keys'][0]['key_ID']
        received = json.loads(cli('distributed_qkdn.clients.sae', 'retrieve', '--sae-id', 'SAE-C', '--peer-sae', 'SAE-A', '--key-id', ident).stdout)
        assert received['result'] == response['result']
        rows = ready()
        assert rows[0]['relay']['plan']['nodes'] == ['A', 'B', 'C'] and rows[0]['relay']['state'] == 'done'
        assert rows[1]['km']['kma']['AB']['consumed']['count'] == 2
        assert rows[2]['km']['kma']['AB']['consumed']['count'] == 2
        assert rows[2]['km']['kma']['BC']['consumed']['count'] == 1
        assert rows[3]['km']['kma']['BC']['consumed']['count'] == 1
        assert rows[2]['km']['ksa']['grants'] == {}
        denied = cli('distributed_qkdn.clients.sae', 'retrieve', '--sae-id', 'SAE-C', '--peer-sae', 'SAE-A', '--key-id', ident, check=False)
        assert denied.returncode != 0 and json.loads(denied.stdout)['status'] == 400
        cli('distributed_qkdn.manager', 'control-link', '--link-id', 'BC', '--action', 'configure',
            '--parameters', '{"loss_probability":0.1,"noise_probability":0.02}')
        noisy = None
        for attempt in range(8):
            noisy = json.loads(cli('distributed_qkdn.manager', 'run-link', '--link-id', 'BC').stdout)['result']
            if noisy['state'] == 'complete' and noisy.get('reconciliation_leak_bits', 0) > 0:
                break
        assert noisy['state'] == 'complete' and noisy['kma_state'] == 'available'
        assert noisy['reconciliation_leak_bits'] > 0
        assert noisy['entropy_budget_bits'] >= 256
        import urllib.request
        dashboard_url = f"http://127.0.0.1:{config['dashboard']['port']}"
        def wait_dashboard(predicate):
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                with urllib.request.urlopen(dashboard_url+'/api/snapshot', timeout=3) as http:
                    view = json.loads(http.read())
                if predicate(view):
                    return view
                time.sleep(.1)
            pytest.fail('dashboard telemetry condition not reached')
        view = wait_dashboard(lambda v: all(r['health'] == 'online' for r in v['nodes'].values()) and
                              v['nodes']['C']['snapshot']['km']['ksa']['grants'].get('delivered') == 1)
        assert view['manager']['relay']['last']['nodes'] == ['A', 'B', 'C']
        assert view['nodes']['A']['snapshot']['km']['kma']['AB']['consumed']['count'] == 2
        assert response['result']['keys'][0]['key'] not in json.dumps(view)
        with urllib.request.urlopen(dashboard_url, timeout=3) as http:
            assert 'Control room' in http.read().decode()
        old_boot = view['nodes']['C']['boot']
        node_processes['C'].terminate()
        node_processes['C'].wait(timeout=12)
        view = wait_dashboard(lambda v: v['nodes']['C']['health'] == 'offline')
        assert view['nodes']['C']['snapshot'] is not None
        node_processes['C'] = start('distributed_qkdn.node', '--node-id', 'C')
        view = wait_dashboard(lambda v: v['nodes']['C']['health'] == 'online' and v['nodes']['C']['boot'] != old_boot)
        assert view['nodes']['C']['restarts'] == 1
    finally:
        for p in reversed(processes):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        for log in logs:
            log.close()
