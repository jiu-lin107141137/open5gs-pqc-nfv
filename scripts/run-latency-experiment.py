#!/usr/bin/env python3
"""VM B UE registration-latency experiment (UERANSIM gNB/UE host).

Measures UE-side Registration Request -> Registration Accept for N distinct
IMSIs, each re-registering on a fixed 10 s schedule (deregister normal ->
automatic re-registration + PDU session).  One run per repeat; between runs
VM A rebuilds the core, so every run after the first needs an explicit
operator confirmation.  Nothing on VM A is changed by this tool.

Examples
  # short trial (default mode=trial, separate results tree)
  sudo python3 scripts/run-latency-experiment.py --profile classical --ues 1 \
      --duration 30 --repeats 1 --core-ready
  # formal runs (explicit)
  sudo python3 scripts/run-latency-experiment.py --profile pqc --ues 10 \
      --duration 300 --repeats 3 --formal --core-ready
  # list runs
  python3 scripts/run-latency-experiment.py --list

gNB: default --gnb-variant ctrl-on (self-built UERANSIM v3.2.7 nr-gnb with
SCTP_NODELAY; primary formal series).  --gnb-variant standard = third-party
ghcr gNB with UERANSIM defaults (supplementary series).  Both TLS profiles of
one series must use the same gNB variant.

Run status: COMPLETED | INTERRUPTED | EXEC_ANOMALY | EXEC_ERROR | ENV_ANOMALY.
Only COMPLETED runs count as repeats; others are kept and never overwritten.
"""
import argparse
import datetime
import json
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from latency import core, runtime as rt  # noqa: E402
from latency.runner import Runner  # noqa: E402

# tracked copy (sha256 52216bb3...), identical to the file used since 2026-11-17
DEFAULT_UE_CONFIG = ROOT / 'docker-open5gs/configs/vmb/ue-vmb-imsi-001011234567891.yaml'
UE_IMAGE = 'ueransim-ue:v3.2.7-rereg-fix'
UE_IMAGE_ID = 'sha256:fa624e3f0638ebf62dca5f23efb6bf0e8770a201fe52a523475705a311e98363'
GNB_IMAGE_ID = 'sha256:a96247879c3e16b49ef1c02177298bf81fa5e987c075ca4599e9e631df87651d'
# SCTP control experiment (trial only): same source build, NODELAY toggled by env
GNB_CTRL_IMAGE_ID = 'sha256:d194a0e4339006c7b2f15a6b7a6474fa3ff6bf558d49e402192255b9f6486a63'
GNB_VARIANTS = {
    # primary series for formal runs (decision 2026-11-18): self-built nr-gnb, SCTP_NODELAY on
    'ctrl-on': {'container': 'gnb-ctrl-on', 'image_id': GNB_CTRL_IMAGE_ID,
                'marker': '[SCTP-CTRL] SCTP_NODELAY=1', 'formal_allowed': True,
                'series': 'primary'},
    # supplementary series (later): third-party ghcr gNB, UERANSIM default (no SCTP_NODELAY)
    'standard': {'container': 'gnb-vmb', 'image_id': GNB_IMAGE_ID, 'marker': None,
                 'formal_allowed': True, 'series': 'supplementary'},
    # control arm only (equivalence check of the self-built image)
    'ctrl-off': {'container': 'gnb-ctrl-off', 'image_id': GNB_CTRL_IMAGE_ID,
                 'marker': '[SCTP-CTRL] SCTP_NODELAY not set', 'formal_allowed': False,
                 'series': 'control'},
}
GNB_BUILD = {
    'ctrl-on': {'image': 'ueransim-gnb:v3.2.7-sctpctrl', 'image_id': GNB_CTRL_IMAGE_ID,
                'source': 'UERANSIM v3.2.7 commit 1d1e154f869260b5e98f6905827b1bd9b8663afc',
                'patch': 'docker/ueransim-gnb-ctrl/gnb-sctp-nodelay-ctrl.patch',
                'env': 'UERANSIM_SCTP_NODELAY=1',
                'change': 'setsockopt(SCTP_NODELAY=1) on the gNB NGAP SCTP client socket only'},
    'ctrl-off': {'image': 'ueransim-gnb:v3.2.7-sctpctrl', 'image_id': GNB_CTRL_IMAGE_ID,
                 'env': 'UERANSIM_SCTP_NODELAY=0', 'change': 'none (UERANSIM default)'},
    'standard': {'image': 'ghcr.io/borjis131/gnb:v3.2.7', 'image_id': GNB_IMAGE_ID,
                 'change': 'none (third-party prebuilt, UERANSIM default)'},
}


def variant_allowed(variant: str, formal: bool) -> bool:
    return GNB_VARIANTS[variant]['formal_allowed'] or not formal


def variant_root(root: Path, variant: str) -> Path:
    # existing layout kept: standard results at <root>/, others under <root>/sctpctrl-<variant>/
    return root if variant == 'standard' else root / f'sctpctrl-{variant}'


def rep_dir(root: Path, mode, profile, ues, rep) -> Path:
    return root / mode / profile / f'ue{ues:03d}' / f'rep{rep}'


def completed(d: Path) -> list[Path]:
    out = []
    for s in d.glob('*/status.json'):
        try:
            if json.loads(s.read_text()).get('status') == 'COMPLETED':
                out.append(s.parent)
        except json.JSONDecodeError:
            pass
    return out


def list_runs(root: Path):
    for s in sorted([*root.glob('*/*/ue*/rep*/*/status.json'),
                     *root.glob('sctpctrl-*/*/*/ue*/rep*/*/status.json')]):
        st = json.loads(s.read_text())
        print(f'{st.get("status", "?"):13s} {s.parent.relative_to(root)}  {st.get("reason", "")[:80]}')


def preflight(a) -> list[str]:
    errs = []
    if os.geteuid() != 0:
        errs.append('run with sudo (setns, tcpdump, docker)')
        return errs
    if not Path(a.ue_config).is_file():
        errs.append(f'UE config missing: {a.ue_config}')
    ue_id = rt.run('docker', 'image', 'inspect', '-f', '{{.Id}}', UE_IMAGE, check=False).strip()
    if ue_id != UE_IMAGE_ID:
        errs.append(f'UE image id {ue_id} != expected {UE_IMAGE_ID}')
    var = GNB_VARIANTS[a.gnb_variant]
    if not variant_allowed(a.gnb_variant, a.formal):
        errs.append(f'gNB variant {a.gnb_variant} is not allowed in formal mode')
    try:
        g = rt.inspect(a.gnb_container)
        if g['Image'] != var['image_id']:
            errs.append(f'gNB image id {g["Image"]} != expected {var["image_id"]} ({a.gnb_variant})')
        if g['HostConfig']['NetworkMode'] != 'host':
            errs.append('gNB container is not host network')
    except RuntimeError:
        errs.append(f'gNB container {a.gnb_container} not found')
    running = rt.run('docker', 'ps', '--filter', f'ancestor={UE_IMAGE}', '--format',
                     '{{.Names}}', check=False).split()
    if running:
        errs.append(f'UE containers already running (stop them first, same IMSIs): {running}')
    if not any(x.startswith(a.ue_bridge_ip + '/') for x in rt.iface_ipv4(a.ue_bridge)):
        errs.append(f'{a.ue_bridge} lacks {a.ue_bridge_ip} (NetworkManager/sleep issue?)')
    if not any(x.startswith(a.vmb_ip + '/') for x in rt.iface_ipv4(a.iface)):
        errs.append(f'{a.iface} lacks {a.vmb_ip}')
    if 'NTPSynchronized=yes' not in rt.run('timedatectl', 'show', check=False):
        errs.append('NTP not synchronized')
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM, 132)
    s.settimeout(None)
    try:
        s.connect((a.core_ip, 38412))
    except OSError as e:
        errs.append(f'SCTP {a.core_ip}:38412 not reachable: {e!r}')
    finally:
        s.close()
    if a.formal and a.duration != 300:
        errs.append('formal mode requires --duration 300')
    if a.formal:
        dirty = rt.run('git', '-C', str(ROOT), 'status', '--porcelain', check=False).strip()
        if dirty and not a.allow_dirty:
            errs.append('git worktree dirty; commit the tool or pass --allow-dirty (recorded)')
    return errs


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--profile', choices=['classical', 'pqc'],
                    help='expected TLS profile on VM A (label only; VM A verifies TLS)')
    ap.add_argument('--ues', type=int, help='number of distinct IMSIs (1..100)')
    ap.add_argument('--duration', type=float, default=300.0, help='window length s (default 300)')
    ap.add_argument('--interval', type=float, default=10.0, help='per-UE trigger period s')
    ap.add_argument('--repeats', type=int, default=3, help='COMPLETED runs wanted (default 3)')
    ap.add_argument('--formal', action='store_true',
                    help='write to the formal tree (default: trial tree)')
    ap.add_argument('--allow-dirty', action='store_true')
    ap.add_argument('--core-ready', action='store_true',
                    help='operator confirms VM A core was rebuilt+verified for THIS profile '
                         '(covers the first run only; later runs prompt)')
    ap.add_argument('--base-imsi', default='imsi-001011234567891')
    ap.add_argument('--ue-config', default=str(DEFAULT_UE_CONFIG))
    ap.add_argument('--gnb-variant', choices=list(GNB_VARIANTS), default='ctrl-on',
                    help='ctrl-on (default, primary formal series: self-built gNB with '
                         'SCTP_NODELAY); standard = ghcr gNB, UERANSIM default (supplementary); '
                         'ctrl-off = control arm, trial only')
    ap.add_argument('--gnb-container', default=None, help='override (default from --gnb-variant)')
    ap.add_argument('--ue-network', default='ueransim-vmb')
    ap.add_argument('--ue-bridge', default='br-158aa05e1676')
    ap.add_argument('--ue-bridge-ip', default='10.200.0.1')
    ap.add_argument('--iface', default='ens33')
    ap.add_argument('--vmb-ip', default='192.168.83.130')
    ap.add_argument('--core-ip', default='192.168.83.133')
    ap.add_argument('--no-pcap', action='store_true')
    ap.add_argument('--max-trigger-lateness', type=float, default=1.0,
                    help='slot skipped as trigger_late beyond this (s)')
    ap.add_argument('--gate-p99-ms', type=float, default=50.0,
                    help='candidate schedule gate (reported, not enforced mid-run)')
    ap.add_argument('--results-root', default=str(ROOT / 'validation-results/latency'))
    ap.add_argument('--list', action='store_true')
    a = ap.parse_args()
    root = Path(a.results_root)
    if a.list:
        list_runs(root)
        return 0
    if not a.profile or not a.ues:
        ap.error('--profile and --ues are required')
    if not 1 <= a.ues <= 100:
        ap.error('--ues must be 1..100')
    mode = 'formal' if a.formal else 'trial'
    if a.gnb_container is None:
        a.gnb_container = GNB_VARIANTS[a.gnb_variant]['container']

    errs = preflight(a)
    if errs:
        print('PREFLIGHT FAILED:\n  - ' + '\n  - '.join(errs))
        return 2

    first = True
    for rep in range(1, a.repeats + 1):
        d = rep_dir(variant_root(root, a.gnb_variant), mode, a.profile, a.ues, rep)
        done = completed(d)
        if done:
            print(f'rep{rep}: already COMPLETED ({done[0].name}); skipping')
            continue
        if not (first and a.core_ready):
            if not sys.stdin.isatty():
                print(f'rep{rep}: needs VM A core rebuild confirmation; stopping (non-interactive).')
                return 0
            ans = input(f'\nrep{rep}: VM A 已重建並驗證 {a.profile} 核心？輸入 {a.profile} 確認，其他鍵結束：')
            if ans.strip() != a.profile:
                print('stopping by operator.')
                return 0
            errs = preflight(a)
            if errs:
                print('PREFLIGHT FAILED:\n  - ' + '\n  - '.join(errs))
                return 2
        first = False
        ts = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        tag = '' if a.gnb_variant == 'standard' else f'-{a.gnb_variant}'
        run_id = f'{mode}-{a.profile}{tag}-ue{a.ues:03d}-r{rep}-{ts}'
        cfg = {
            'run_id': run_id, 'mode': mode, 'repeat': rep, 'profile': a.profile,
            'ues': a.ues, 'duration': a.duration, 'interval': a.interval,
            'base_imsi': a.base_imsi, 'ue_config': str(Path(a.ue_config).resolve()),
            'ue_image': UE_IMAGE, 'gnb_container': a.gnb_container,
            'ue_network': a.ue_network, 'ue_bridge': a.ue_bridge,
            'ue_bridge_ip': a.ue_bridge_ip, 'iface': a.iface, 'vmb_ip': a.vmb_ip,
            'core_ip': a.core_ip, 'pcap': not a.no_pcap,
            'max_trigger_lateness': a.max_trigger_lateness, 'gate_p99_ms': a.gate_p99_ms,
            'timeouts': dict(core.DEFAULT_TIMEOUTS), 'ng_setup_timeout': 20.0,
            'switch_off_wait': 15.0, 'repo_root': str(ROOT),
            'gnb_variant': a.gnb_variant, 'gnb_marker': GNB_VARIANTS[a.gnb_variant]['marker'],
            'gnb_series': GNB_VARIANTS[a.gnb_variant]['series'],
            'gnb_build': GNB_BUILD[a.gnb_variant],
        }
        print(f'== {run_id}')
        status = Runner(cfg, d / run_id).execute()
        print(f'== {run_id}: {status}  ({d / run_id})')
        if status == 'INTERRUPTED':
            return 130
        if status != 'COMPLETED':
            print('run not COMPLETED; stopping (kept for inspection).')
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
