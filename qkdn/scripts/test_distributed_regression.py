#!/usr/bin/env python3
"""Run distributed regression checks sequentially, retaining metadata-only results."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
import re
import shlex
from pathlib import Path
import signal
import subprocess
import sys
import time
import threading
import uuid


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from distributed_qkdn.common.failures import TEST_FAILURE_CODES


def plan(compose, bundle, output, messages=20, direct=None, expiry=False, https_expiry=None, relay_expiry=None,
         controller_restart=False, channel_update=False, config_recovery=False, mesh=None):
    simulator = [sys.executable, str(ROOT/'scripts/test_docker_simulation.py'), '--compose', str(compose)]
    chat = [sys.executable, '-m', 'distributed_qkdn.clients.chat']
    steps = [(name, simulator+args) for name, args in [
        ('relay_graceful_restart', []), ('reservation_crash', ['--crash']),
        ('relay_crash_recovery', ['--relay-crash']), ('relay_orphan_recovery', ['--recovery']),
        ('inventory_recovery', ['--inventory-recovery', '--timeout', '600'])]]
    steps += [(name, chat+[command, '--bundle', str(bundle), *args]) for name, command, args in [
        ('chat_persistent', 'check', ['--persistent-sae']),
        ('chat_relay_outage', 'check-outage', ['--persistent-sae']),
        ('chat_worker_failure', 'check-worker-failure', []),
        ('chat_load', 'load', ['--persistent-sae', '--messages', str(messages), '--concurrency', '2',
                              '--output', str(output/'load.json')])]]
    if expiry:
        steps.append(('isolated_km_expiry', [sys.executable, str(ROOT/'scripts/test_docker_expiry.py'),
                                           '--compose', str(compose)]))
    if https_expiry:
        steps.append(('sae_https_expiry', [sys.executable, str(ROOT/'scripts/test_docker_https_expiry.py'),
                                          '--compose', str(https_expiry)]))
    if direct:
        steps.append(('direct_delivery_recovery', [sys.executable, str(ROOT/'scripts/test_docker_simulation.py'),
            '--compose', str(direct), '--direct-recovery']))
    if relay_expiry:
        steps.append(('relay_forwarding_expiry', [sys.executable, str(ROOT/'scripts/test_docker_relay_expiry.py'),
                                                 '--compose', str(relay_expiry)]))
    if controller_restart:
        steps.append(('chat_controller_restart', chat+['check-controller-restart', '--bundle', str(bundle),
                                                      '--persistent-sae']))
    if channel_update:
        steps.append(('chat_channel_update', chat+['check-channel-update', '--bundle', str(bundle),
                                                  '--persistent-sae']))
    if config_recovery:
        steps.append(('channel_configuration_recovery', [sys.executable,
            str(ROOT/'scripts/test_docker_config_recovery.py'), '--compose', str(compose)]))
    if mesh:
        steps.append(('eight_node_alternate_route', [sys.executable,
            str(ROOT/'scripts/test_docker_mesh.py'), '--compose', str(mesh)]))
    return steps


class PreflightError(ValueError):
    """Operator-actionable error assembled only from validated metadata."""


def project_config(compose):
    try:
        config = json.loads(compose.read_text())
        if (not isinstance(config, dict) or not isinstance(config.get('name'), str)
                or not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', config['name'])
                or not isinstance(config.get('services'), dict) or 'manager' not in config['services']
                or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name) for name in config['services'])):
            raise ValueError('invalid project metadata')
        return config
    except (OSError, ValueError, TypeError):
        raise PreflightError('Missing, unreadable or invalid Compose configuration: '+str(compose)) from None


def required_services(config):
    return [name for name in config['services']
            if name == 'manager' or name == 'dashboard' or name.startswith('node-')]


def startup_command(compose, config):
    return ['docker','compose','-f',str(compose),'up','-d','--no-build','--pull','never',
            '--wait','--wait-timeout','180',*required_services(config)]


def snapshot(compose, start_required=False):
    config = project_config(compose)
    project = config['name']
    def docker(command, timeout=30):
        try:
            response = subprocess.run(command,capture_output=True,text=True,timeout=timeout)
        except (OSError,subprocess.SubprocessError):
            raise PreflightError('Docker command failed or timed out for project '+project+'. Check Docker access and daemon state.') from None
        if response.returncode:
            raise PreflightError('Cannot inspect/start project '+project+'. Check Docker access (use sudo) and run: '+
                shlex.join(['sudo','docker','compose','-f',str(compose),'ps']))
        return response
    oneoffs = docker(['docker','ps','-q','--filter','label=com.docker.compose.project='+project,
                      '--filter','label=com.docker.compose.oneoff=True'])
    if oneoffs.stdout.strip():
        raise PreflightError('Project '+project+' has active SAE/fault one-off containers. Close other chat clients/tests before regression.')
    base = ['docker','compose','-f',str(compose)]
    running = docker(base+['ps','--status','running','--services']).stdout.split()
    required = required_services(config)
    missing = sorted(set(required)-set(running))
    if missing and not start_required:
        raise PreflightError('Project '+project+' is missing running services: '+', '.join(missing)+
            '\nStart them with:\n  '+shlex.join(['sudo',*startup_command(compose,config)])+
            '\nOr rerun with --start-required to start only selected deployments.')
    if start_required:
        print('Preflight: starting/waiting for selected project '+project,flush=True)
        docker(startup_command(compose,config),timeout=210)
        running = docker(base+['ps','--status','running','--services']).stdout.split()
        missing_after = sorted(set(required)-set(running))
        if missing_after:
            raise PreflightError('Project '+project+' still lacks services: '+', '.join(missing_after))
    return {'compose':str(compose),'project':project,'running':running,
            'started_services':missing if start_required else []}


def restore(project):
    """Restore normal services only if no state-owning one-off container remains."""
    try:
        oneoffs = subprocess.run(['docker', 'ps', '-q', '--filter',
            'label=com.docker.compose.project='+project['project'], '--filter',
            'label=com.docker.compose.oneoff=True'], capture_output=True, text=True, timeout=30)
        if oneoffs.returncode or oneoffs.stdout.strip():
            return 'manual_check_required_oneoff_or_docker_error'
        base = ['docker', 'compose', '-f', project['compose']]
        result = subprocess.run(base+['start', *project['running']], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=90)
        if result.returncode: return 'manual_check_required_start_failed'
        if 'dashboard' in project['running']:
            result = subprocess.run(base+['up', '-d', '--no-deps', '--force-recreate', 'dashboard'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
            if result.returncode: return 'manual_check_required_dashboard_failed'
        return 'restored_start_requested'
    except (OSError, subprocess.TimeoutExpired):
        return 'manual_check_required_cleanup_error'


def stop(process):
    if process.poll() is not None: return
    # Existing test finally blocks clean up on KeyboardInterrupt.
    os.killpg(process.pid, signal.SIGINT)
    try: process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def execute(command, timeout):
    started = time.monotonic()
    process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
    diagnostic = []
    def collect():
        # Drain stderr without storing raw text, tracebacks, keys or messages.
        with process.stderr:
            for line in iter(lambda: process.stderr.readline(4096), b''):
                if line.startswith(b'DIAGNOSTIC: ') and line.endswith(b'\n'):
                    code = line[12:].strip().decode('ascii', errors='replace')
                    if code in TEST_FAILURE_CODES: diagnostic[:] = [code]
    reader = threading.Thread(target=collect, name='regression-diagnostics', daemon=True)
    reader.start()
    try:
        while True:
            remaining = timeout-(time.monotonic()-started)
            if remaining <= 0:
                stop(process)
                reader.join(timeout=2)
                return 'timed_out', process.returncode, time.monotonic()-started, 'step_timeout'
            try:
                code = process.wait(timeout=min(30, remaining))
                reader.join(timeout=2)
                return ('passed' if code == 0 else 'failed'), code, time.monotonic()-started, (diagnostic[-1] if diagnostic else None)
            except subprocess.TimeoutExpired:
                print(f'  Still running ({int(time.monotonic()-started)}s)', flush=True)
    finally:
        if process.poll() is None: stop(process)


def save(path, report):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w') as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')
        stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose', type=Path, default=ROOT/'dist/qkdn-docker/compose.json')
    parser.add_argument('--bundle', type=Path, default=ROOT/'dist/qkdn-chat')
    parser.add_argument('--include-direct', action='store_true')
    parser.add_argument('--include-expiry', action='store_true', help='include isolated Docker KM expiry checks')
    parser.add_argument('--include-https-expiry', action='store_true', help='include dedicated short-TTL SAE HTTPS checks')
    parser.add_argument('--expiry-compose', type=Path, default=ROOT/'dist/qkdn-expiry/compose.json')
    parser.add_argument('--include-relay-expiry', action='store_true', help='include delayed-hop key expiry checks')
    parser.add_argument('--include-controller-restart', action='store_true', help='restart manager during active chat traffic')
    parser.add_argument('--include-channel-update', action='store_true', help='change AB loss/noise during chat and restore policy')
    parser.add_argument('--include-config-recovery', action='store_true', help='interrupt channel activation and reconcile after node restart')
    parser.add_argument('--include-mesh', action='store_true', help='include eight-node delivery, alternate routing and recovery')
    parser.add_argument('--mesh-compose', type=Path, default=ROOT/'dist/qkdn-mesh8/compose.json')
    parser.add_argument('--relay-expiry-compose', type=Path, default=ROOT/'dist/qkdn-relay-expiry/compose.json')
    parser.add_argument('--direct-compose', type=Path, default=ROOT/'dist/qkdn-direct/compose.json')
    parser.add_argument('--messages', type=int, default=20)
    parser.add_argument('--step-timeout', type=int, default=900)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--start-required', action='store_true', help='start/wait for selected projects using existing images; preserve volumes')
    args = parser.parse_args()
    if not 1 <= args.messages <= 1000 or not 60 <= args.step_timeout <= 3600:
        parser.error('messages must be 1–1000 and step timeout 60–3600 seconds')
    os.umask(0o077)
    (ROOT/'dist').mkdir(exist_ok=True)
    lease = (ROOT/'dist/.regression.lock').open('a')
    projects = []
    report = None
    output = None
    try:
        try:
            fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PreflightError('Another regression runner holds dist/.regression.lock. Wait for it to finish.') from None
        compose, bundle = args.compose.resolve(), args.bundle.resolve()
        for name in ('alice', 'bob'):
            path = bundle/name/'chat.json'
            try:
                config = json.loads(path.read_text())
                matches = Path(config['compose']).resolve() == compose
            except (OSError,ValueError,KeyError,TypeError):
                raise PreflightError('Missing, unreadable or invalid chat configuration: '+str(path)) from None
            if not matches:
                raise PreflightError('Chat bundle '+name+' points to a different project; use matching --bundle and --compose paths.')
        selected = [(compose,None)]
        if args.include_direct: selected.append((args.direct_compose.resolve(),None))
        if args.include_https_expiry:
            selected.append((args.expiry_compose.resolve(),'qkdn-expiry'))
        if args.include_relay_expiry:
            selected.append((args.relay_expiry_compose.resolve(),'qkdn-relay-expiry'))
        if args.include_mesh:
            selected.append((args.mesh_compose.resolve(),'qkdn-mesh8'))
        names = set()
        for path, expected in selected:
            project = project_config(path)['name']
            if expected and project != expected:
                raise PreflightError('Expected project '+expected+' in '+str(path)+', found '+project+'.')
            if project in names:
                raise PreflightError('Selected deployments share project name '+project+'; choose distinct projects.')
            names.add(project)
        output = (args.output or ROOT/'dist/regression'/(
            datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid.uuid4().hex[:8])).resolve()
        if output.exists():
            raise PreflightError('Report directory already exists: '+str(output)+'. Choose a new --output directory.')
        for path, _ in selected:
            projects.append(snapshot(path,True) if args.start_required else snapshot(path))
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
        steps = plan(compose, bundle, output, args.messages,
                     args.direct_compose.resolve() if args.include_direct else None, args.include_expiry,
                     args.expiry_compose.resolve() if args.include_https_expiry else None,
                     args.relay_expiry_compose.resolve() if args.include_relay_expiry else None,
                     args.include_controller_restart, args.include_channel_update, args.include_config_recovery,
                     args.mesh_compose.resolve() if args.include_mesh else None)
        report = {'started_utc': datetime.now(timezone.utc).isoformat(), 'status': 'running',
                  'deployments': [{'project': p['project'],'compose':p['compose'],
                                   'started_services':p.get('started_services',[])} for p in projects],
                  'steps': [{'name': name, 'status': 'not_run'} for name, _ in steps], 'cleanup': []}
        save(output/'summary.json', report)
        for index, (name, command) in enumerate(steps):
            print(f'[{index+1}/{len(steps)}] {name}', flush=True)
            report['steps'][index]['status'] = 'running'
            save(output/'summary.json', report)
            status, code, duration, diagnostic = execute(command, args.step_timeout)
            report['steps'][index].update(status=status, exit_code=code, duration_seconds=round(duration, 3))
            if diagnostic:
                report['steps'][index]['diagnostic'] = diagnostic
            save(output/'summary.json', report)
            print('  '+status.upper()+(' · '+diagnostic if diagnostic else ''), flush=True)
            if status != 'passed':
                report['status'] = 'failed'
                break
        else:
            report['status'] = 'passed'
    except KeyboardInterrupt:
        if report:
            report['status'] = 'interrupted'
            for step in report['steps']:
                if step['status'] == 'running': step['status'] = 'interrupted'
        print('Regression interrupted; requesting cleanup.', flush=True)
    except PreflightError as error:
        if report:
            report['status']='failed'
            for step in report['steps']:
                if step['status']=='running': step['status']='failed'
        print('Preflight failed: '+str(error),flush=True)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        if report:
            report['status'] = 'failed'
            for step in report['steps']:
                if step['status'] == 'running': step['status'] = 'failed'
        print('Regression failed: check Docker access, running services, bundle paths, and unused output directory.', flush=True)
    finally:
        if report:
            for project in projects:
                state = restore(project)
                report['cleanup'].append({'project': project['project'], 'status': state})
                if state != 'restored_start_requested' and report['status'] == 'passed':
                    report['status'] = 'cleanup_failed'
            report['finished_utc'] = datetime.now(timezone.utc).isoformat()
            save(output/'summary.json', report)
            print('Summary: '+str(output/'summary.json'), flush=True)
        lease.close()
    return 0 if report and report['status'] == 'passed' else 1


if __name__ == '__main__':
    sys.exit(main())
