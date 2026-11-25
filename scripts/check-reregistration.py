#!/usr/bin/env python3
"""Single-UE diagnostic only; not a performance benchmark."""
import datetime
import os
import json
from pathlib import Path
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
NODE = 'imsi-001011234567891'

def command(*args, timeout=8):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f'{args}: exit {p.returncode}\n{p.stdout}')
    return p.stdout

def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def main():
    if os.geteuid() != 0:
        raise SystemExit('Run: sudo python3 scripts/check-reregistration.py')
    # Record and verify the actual runtime profile, not the image tag.
    profiles = set()
    metadata = {}
    for name in ('nrf', 'amf', 'smf', 'ausf', 'udm', 'udr', 'pcf', 'nssf', 'bsf', 'ue', 'gnb'):
        data = json.loads(command('docker', 'inspect', name))[0]
        metadata[name] = {'image_id': data['Image'], 'image': data['Config']['Image']}
        if name not in ('ue', 'gnb'):
            env = dict(item.split('=', 1) for item in data['Config'].get('Env', []) if '=' in item)
            profiles.add(env.get('OGS_TLS_PROFILE', 'pqc'))
    if len(profiles) != 1 or not profiles.issubset({'classical', 'pqc'}):
        raise SystemExit('Mixed or invalid runtime TLS profiles: ' + str(profiles))
    profile = profiles.pop()
    dest = ROOT / 'validation-results' / ('rereg-20s-' + profile + '-'  + datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    dest.mkdir(parents=True)
    (dest / 'metadata.json').write_text(json.dumps({'profile': profile, 'containers': metadata}, indent=2))
    report = dest / 'report.txt'
    def log(msg):
        print(msg, flush=True)
        with report.open('a') as f:
            f.write(msg + '\n')
        report.chmod(0o644)
    def cli(action):
        return command('docker', 'exec', 'ue', '/UERANSIM/nr-cli', NODE, '-e', action)
    def ready():
        for name in ('gnb', 'ue', 'amf', 'nrf'):
            if command('docker', 'inspect', '-f', '{{.State.Running}}', name).strip() != 'true':
                raise RuntimeError(name + ' is not running')
        status, sessions = cli('status'), cli('ps-list')
        if 'rm-state: RM-REGISTERED' not in status or 'state: PS-ACTIVE' not in sessions:
            raise RuntimeError('UE not ready\n' + status + sessions)
        return status, sessions
    started = utc()
    try:
        image = command('docker', 'inspect', '-f', '{{.Config.Image}}', 'ue').strip()
        if image != 'ueransim-ue:v3.2.7-rereg-fix':
            raise RuntimeError('Unexpected UE image: ' + image)
        ready()
        log('TLS profile: ' + profile)
        log('Diagnostic: 10 rounds, start-to-start interval >=20s; stop on anomalies.')
        last_start = None
        for index in range(1, 11):
            if last_start is not None:
                time.sleep(max(0, last_start + 20 - time.monotonic()))
            ready()
            since = utc()
            last_start = time.monotonic()
            log(f'ROUND {index} start {since}')
            log(cli('deregister normal').strip())
            deadline = last_start + 18
            while True:
                logs = command('docker', 'logs', '--since=' + since, 'ue')
                (dest / f'round-{index:02d}.log').write_text(logs)
                if ('Registration Accept ignored' in logs or
                    re.search(r'NAS timer\[3511\] expired', logs) or
                    '[REREG-GATE] No RRC release' in logs):
                    raise RuntimeError(f'ROUND {index}: retry/state/gate timeout detected')
                complete = all(event in logs for event in (
                    'De-registration is successful', 'Initial Registration is successful',
                    'PDU Session establishment is successful'))
                if complete:
                    status, sessions = ready()
                    (dest / f'round-{index:02d}-status.txt').write_text(status + sessions)
                    log(f'ROUND {index} PASS; gate_waits={logs.count("[REREG-GATE] Waiting")}; '
                        f'gate_releases={logs.count("[REREG-GATE] Old RRC release handled")}')
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'ROUND {index}: no complete recovery within 18s')
                time.sleep(0.5)
        log('REREG_20S_DIAGNOSTIC_PASSED: 10/10. Not formal performance data.')
    except (RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        log('DIAGNOSTIC_STOPPED: ' + str(exc))
        return 1
    finally:
        for name in ('ue', 'gnb', 'amf', 'nrf'):
            try:
                (dest / (name + '.log')).write_text(command('docker', 'logs', '--since=' + started, name))
            except Exception as exc:
                log(f'Could not collect {name} log: {exc}')
        for path in dest.iterdir():
            path.chmod(0o644)
        log('Results: ' + str(dest))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
