#!/usr/bin/env python3
"""VM B (gNB/UE-only host) single-UE re-registration diagnostic.

Cross-VM variant of check-reregistration.py. The core NFs run on VM A, so
this script does NOT inspect any NF container. The TLS profile is supplied
by the operator (as reported by VM A) and recorded as "declared".

Diagnostic only; not a performance benchmark. Per-round timestamps are kept
for traceability but must not be reported as formal latency data.
"""
import argparse
import csv
import datetime
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_UE_IMAGE = 'ueransim-ue:v3.2.7-rereg-fix'

# Anomalies that stop the run immediately (strings verified in the nr-ue binary).
ANOMALIES = [
    ('accept_ignored', re.compile(r'Registration Accept ignored')),
    ('t3511_retry', re.compile(r'NAS timer\[3511\] expired')),
    ('nas_timer_expired', re.compile(r'NAS timer\[\d+\] expired')),
    ('gate_timeout', re.compile(r'\[REREG-GATE\] No RRC release')),
    ('error_log', re.compile(r'\[(error|critical)\]')),
]
GNB_ANOMALIES = [
    ('gnb_error_log', re.compile(r'\[(error|critical)\]')),
    ('gnb_sctp_lost', re.compile(r'SCTP.*(closed|lost|shutdown|abort)', re.I)),
]
TS = re.compile(r'^\S+ \[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})\]')


def command(*args, timeout=8):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f'{args}: exit {p.returncode}\n{p.stdout}')
    return p.stdout


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def first_ts(lines, needle, after=0):
    """Return (index, UERANSIM timestamp) of first line containing needle."""
    for i in range(after, len(lines)):
        if needle in lines[i]:
            m = TS.match(lines[i])
            return i, (m.group(1) if m else None)
    return None, None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--profile', required=True, choices=['classical', 'pqc'],
                    help='TLS profile currently running on VM A (declared by operator)')
    ap.add_argument('--ue', default='ue-vmb-1')
    ap.add_argument('--gnb', default='gnb-vmb')
    ap.add_argument('--imsi', default='imsi-001011234567891')
    ap.add_argument('--rounds', type=int, default=10)
    ap.add_argument('--interval', type=float, default=20.0,
                    help='fixed schedule period in seconds; round i is planned at '
                         't0 + (i-1)*interval (no drift)')
    ap.add_argument('--guard', type=float, default=0.5,
                    help='round i must fully recover by planned(i+1) - guard; the '
                         'guard window is used for the pre-trigger readiness check')
    ap.add_argument('--max-lateness', type=float, default=0.5,
                    help='max allowed actual-minus-planned trigger delay; beyond it '
                         'the run stops as "cannot sustain period"')
    ap.add_argument('--core-ip', default='192.168.203.131')
    ap.add_argument('--iface', default='ens33')
    ap.add_argument('--no-pcap', action='store_true')
    a = ap.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('Run: sudo python3 scripts/check-reregistration-vmb.py --profile <classical|pqc>')
    if not 0 < a.guard < a.interval:
        raise SystemExit('--guard must be in (0, interval)')
    recovery_budget = a.interval - a.guard

    meta = {'host_role': 'VM B (gNB/UE only)', 'core_ip': a.core_ip,
            'tls_profile_declared': a.profile,
            'tls_profile_note': 'declared by operator from VM A; not verifiable on VM B',
            'interval_s': a.interval, 'rounds': a.rounds, 'imsi': a.imsi,
            'schedule': 'fixed: planned(i) = t0 + (i-1)*interval',
            'recovery_deadline': f'planned(i) + {recovery_budget}s (= planned(i+1) - guard)',
            'guard_s': a.guard, 'max_lateness_s': a.max_lateness,
            'on_overrun': 'stop, record CANNOT_SUSTAIN_PERIOD; never postpone or force deregister',
            'git_commit': command('git', '-C', str(ROOT), 'rev-parse', 'HEAD').strip(),
            'containers': {}}
    for name in (a.ue, a.gnb):
        d = json.loads(command('docker', 'inspect', name))[0]
        meta['containers'][name] = {'image': d['Config']['Image'], 'image_id': d['Image'],
                                    'network_mode': d['HostConfig']['NetworkMode'],
                                    'privileged': d['HostConfig']['Privileged'],
                                    'cap_add': d['HostConfig']['CapAdd']}
    if meta['containers'][a.ue]['image'] != EXPECTED_UE_IMAGE:
        raise SystemExit('Unexpected UE image: ' + meta['containers'][a.ue]['image'])
    meta['timedatectl'] = command('timedatectl', 'show').strip().splitlines()

    tag = f'rereg-{int(a.interval)}s-vmb-{a.profile}-' + \
        datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    dest = ROOT / 'validation-results' / tag
    dest.mkdir(parents=True)
    (dest / 'metadata.json').write_text(json.dumps(meta, indent=2))
    report = dest / 'report.txt'

    def log(msg):
        print(msg, flush=True)
        with report.open('a') as f:
            f.write(msg + '\n')

    def cli(action):
        return command('docker', 'exec', a.ue, '/UERANSIM/nr-cli', a.imsi, '-e', action)

    def ready():
        for name in (a.gnb, a.ue):
            if command('docker', 'inspect', '-f', '{{.State.Running}}', name).strip() != 'true':
                raise RuntimeError(name + ' is not running')
        status, sessions = cli('status'), cli('ps-list')
        if 'rm-state: RM-REGISTERED' not in status or 'state: PS-ACTIVE' not in sessions:
            raise RuntimeError('UE not ready\n' + status + sessions)
        return status, sessions

    pcap = None
    if not a.no_pcap:
        pcap = subprocess.Popen(
            ['tcpdump', '-i', a.iface, '--immediate-mode', '-U', '-w', str(dest / 'ngap-gtpu.pcap'),
             f'host {a.core_ip} and (sctp or udp port 2152)'],
            stdout=subprocess.DEVNULL, stderr=open(dest / 'tcpdump.log', 'w'))
        time.sleep(1)

    rows = []
    started = utc()
    rc = 0

    def iso(wall):
        return datetime.datetime.fromtimestamp(wall, datetime.timezone.utc).isoformat()

    try:
        ready()
        log(f'TLS profile (declared from VM A): {a.profile}; core {a.core_ip}')
        log(f'Diagnostic: {a.rounds} rounds, fixed period {a.interval}s, recovery deadline '
            f'planned+{recovery_budget}s, max trigger lateness {a.max_lateness}s; '
            'stop on first anomaly. Not formal performance data.')
        # Anchor the fixed schedule 1 s from now; map monotonic -> wall clock once.
        t0_mono = time.monotonic() + 1.0
        t0_wall = time.time() + (t0_mono - time.monotonic())
        log(f'SCHEDULE t0 {iso(t0_wall)}')
        for index in range(1, a.rounds + 1):
            planned_mono = t0_mono + (index - 1) * a.interval
            planned_utc = iso(t0_wall + (index - 1) * a.interval)
            # Readiness is checked inside the guard window before the planned time.
            time.sleep(max(0, planned_mono - a.guard - time.monotonic()))
            try:
                ready()
            except RuntimeError as exc:
                raise RuntimeError(f'CANNOT_SUSTAIN_PERIOD: ROUND {index} planned {planned_utc}: '
                                   f'UE not recovered at trigger time; not forcing deregister. {exc}')
            time.sleep(max(0, planned_mono - time.monotonic()))
            lateness = time.monotonic() - planned_mono
            if lateness > a.max_lateness:
                raise RuntimeError(f'CANNOT_SUSTAIN_PERIOD: ROUND {index} planned {planned_utc}: '
                                   f'trigger would be {lateness:.3f}s late (> {a.max_lateness}s)')
            since = utc()
            trigger_wall = time.time()
            log(f'ROUND {index} planned {planned_utc} actual {iso(trigger_wall)} '
                f'lateness {lateness * 1000:.0f} ms')
            log(cli('deregister normal').strip())
            deadline = planned_mono + recovery_budget
            while True:
                logs = command('docker', 'logs', '-t', '--since=' + since, a.ue)
                glogs = command('docker', 'logs', '-t', '--since=' + since, a.gnb)
                (dest / f'round-{index:02d}-ue.log').write_text(logs)
                (dest / f'round-{index:02d}-gnb.log').write_text(glogs)
                hits = [k for k, rx in ANOMALIES if rx.search(logs)] + \
                       [k for k, rx in GNB_ANOMALIES if rx.search(glogs)]
                if hits:
                    raise RuntimeError(f'ROUND {index}: anomaly detected: {hits}')
                complete = all(e in logs for e in (
                    'De-registration is successful', 'Initial Registration is successful',
                    'PDU Session establishment is successful'))
                if complete:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'CANNOT_SUSTAIN_PERIOD: ROUND {index}: no complete '
                                       f'recovery within {recovery_budget}s of planned trigger '
                                       f'(next planned {iso(t0_wall + index * a.interval)})')
                time.sleep(0.2)
            detected_wall = time.time()

            # Ordering checks on this round's UE log.
            lines = logs.splitlines()
            i_dereg, t_dereg = first_ts(lines, 'De-registration is successful')
            i_wait, _ = first_ts(lines, '[REREG-GATE] Waiting')
            i_rel, _ = first_ts(lines, '[REREG-GATE] Old RRC release handled')
            i_req, t_req = first_ts(lines, 'Sending Initial Registration', i_dereg or 0)
            i_acc, t_acc = first_ts(lines, 'Registration accept received', i_req or 0)
            i_pdu, t_pdu = first_ts(lines, 'PDU Session establishment is successful', i_acc or 0)
            if None in (i_req, i_acc, i_pdu) or not (i_dereg < i_req < i_acc < i_pdu):
                raise RuntimeError(f'ROUND {index}: unexpected event order '
                                   f'dereg={i_dereg} req={i_req} acc={i_acc} pdu={i_pdu}')
            if i_wait is not None and (i_rel is None or not i_wait < i_rel < i_req):
                raise RuntimeError(f'ROUND {index}: gate waited but release/registration '
                                   f'order wrong wait={i_wait} rel={i_rel} req={i_req}')
            n_req = logs.count('Sending Initial Registration')
            if n_req != 1:
                raise RuntimeError(f'ROUND {index}: {n_req} Initial Registration attempts (retry)')

            status, sessions = ready()
            (dest / f'round-{index:02d}-status.txt').write_text(status + sessions)
            ip = re.search(r'address: (\S+)', sessions)

            def ms(t0, t1):
                f = '%Y-%m-%d %H:%M:%S.%f'
                return round((datetime.datetime.strptime(t1, f) -
                              datetime.datetime.strptime(t0, f)).total_seconds() * 1000)
            # Docker -t timestamps (host clock, UTC, ns) of key UE events.
            def dts(i):
                return lines[i].split(' ', 1)[0] if i is not None else ''
            row = {'round': index, 'planned_trigger_utc': planned_utc,
                   'actual_trigger_utc': iso(trigger_wall),
                   'trigger_lateness_ms': round(lateness * 1000),
                   'recovered_detected_utc': iso(detected_wall),
                   'recovery_margin_to_next_planned_ms':
                       round((t0_wall + index * a.interval - detected_wall) * 1000),
                   'dereg_ok_docker_utc': dts(i_dereg), 'reg_request_docker_utc': dts(i_req),
                   'reg_accept_docker_utc': dts(i_acc), 'pdu_ok_docker_utc': dts(i_pdu),
                   'dereg_ok': t_dereg,
                   'reg_request': t_req, 'reg_accept': t_acc, 'pdu_ok': t_pdu,
                   'req_to_accept_ms_diag': ms(t_req, t_acc),
                   'gate_waits': logs.count('[REREG-GATE] Waiting'),
                   'gate_releases': logs.count('[REREG-GATE] Old RRC release handled'),
                   'reg_attempts': n_req, 'pdu_ip': ip.group(1) if ip else ''}
            rows.append(row)
            log(f'ROUND {index} PASS; recovered {iso(detected_wall)} margin '
                f'{row["recovery_margin_to_next_planned_ms"]} ms; '
                f'req->accept {row["req_to_accept_ms_diag"]} ms (diag); '
                f'gate_waits={row["gate_waits"]} gate_releases={row["gate_releases"]} '
                f'ip={row["pdu_ip"]}')
        log(f'REREG_{int(a.interval)}S_VMB_DIAGNOSTIC_PASSED: {len(rows)}/{a.rounds}. '
            'Not formal performance data.')
    except (RuntimeError, subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        log('DIAGNOSTIC_STOPPED: ' + str(exc))
        rc = 1
    finally:
        meta['run_start_utc'] = started
        meta['run_end_utc'] = utc()
        meta['result'] = 'PASS' if rc == 0 else 'STOPPED'
        (dest / 'metadata.json').write_text(json.dumps(meta, indent=2))
        if rows:
            with (dest / 'rounds.csv').open('w', newline='') as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
        for name in (a.ue, a.gnb):
            try:
                (dest / (name + '.log')).write_text(
                    command('docker', 'logs', '-t', '--since=' + started, name))
            except Exception as exc:
                log(f'Could not collect {name} log: {exc}')
        if pcap:
            time.sleep(2)  # let in-flight / buffered packets be written
            pcap.send_signal(signal.SIGINT)
            try:
                pcap.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pcap.kill()
        log('Results: ' + str(dest))
        uid = int(os.environ.get('SUDO_UID', 0))
        gid = int(os.environ.get('SUDO_GID', 0))
        for p in [dest, *dest.iterdir()]:
            os.chown(p, uid, gid)
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
