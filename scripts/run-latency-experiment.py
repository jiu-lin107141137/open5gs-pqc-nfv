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
import re
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from latency import core, runtime as rt  # noqa: E402
from latency.runner import Runner  # noqa: E402
from latency import matrix as mx  # noqa: E402
from latency.vma import VmaGate, GateError  # noqa: E402
import copy  # noqa: E402
import pwd  # noqa: E402
import subprocess  # noqa: E402

# tracked copy (sha256 52216bb3...), identical to the file used since 2026-11-17
DEFAULT_UE_CONFIG = ROOT / 'docker-open5gs/configs/vmb/ue-vmb-imsi-001011234567891.yaml'
# UE image v2 (2026-11-19): rereg-release.patch + startup-plmn-guard.patch
# (docker/ueransim-fix/Dockerfile.v2).  Results live under <results-root>/uev2/.
UE_IMAGE = 'ueransim-ue:v3.2.7-rereg-startup-fix'
UE_IMAGE_ID = 'sha256:4b5bbebe44e6f0e2d9fb0f4e643ac7cdf02a5594ec776bdcc02afb5b292ef1b2'
UE_SERIES = 'uev2'
# previous image (v1, rereg-release.patch only); still checked so it never runs alongside
UE_IMAGES_ALL = [UE_IMAGE, 'ueransim-ue:v3.2.7-rereg-fix']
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
    # <root>/<UE_SERIES>/ then (kept layout) standard at top, others under sctpctrl-<variant>/
    base = root / UE_SERIES
    return base if variant == 'standard' else base / f'sctpctrl-{variant}'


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
    for s in sorted(root.rglob('status.json')):
        st = json.loads(s.read_text())
        v = s.parent / 'vma.json'
        vma = '-' if not v.exists() else ('vma_ok' if json.loads(v.read_text()).get('vma_ok') else 'VMA_NOT_OK')
        print(f'{st.get("status", "?"):13s} {vma:10s} {s.parent.relative_to(root)}  {st.get("reason", "")[:70]}')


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
    gnb_running = [n for n in rt.run('docker', 'ps', '--format', '{{.Names}}', check=False).split()
                   if n in {v['container'] for v in GNB_VARIANTS.values()}]
    if gnb_running:
        errs.append(f'gNB containers already running (stop first): {gnb_running}')
    running = []
    for img in UE_IMAGES_ALL:
        running += rt.run('docker', 'ps', '--filter', f'ancestor={img}', '--format',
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


def build_cfg(a, mode, profile, ues, rep, run_id) -> dict:
    return {
        'run_id': run_id, 'mode': mode, 'repeat': rep, 'profile': profile,
        'ues': ues, 'duration': a.duration, 'interval': a.interval,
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


def user_home() -> Path:
    return Path(pwd.getpwnam(os.environ.get('SUDO_USER') or pwd.getpwuid(os.getuid()).pw_name).pw_dir)


def make_gate(a, log_path=None) -> VmaGate:
    if not a.vma_user:
        raise SystemExit('--vma-user is required for VM A gate operations')
    return VmaGate(a.core_ip, a.vma_user, a.vma_key, a.vma_known_hosts, log_path)


def pin_hostkey(a) -> int:
    """Fetch VM A ed25519 host key, compare with the fingerprint VM A reported, pin it."""
    out = subprocess.run(['ssh-keyscan', '-t', 'ed25519', a.core_ip], capture_output=True,
                         text=True, timeout=15).stdout
    lines = [l for l in out.splitlines() if l and not l.startswith('#')]
    if len(lines) != 1:
        print('ssh-keyscan returned', len(lines), 'keys; refusing')
        return 1
    fp = subprocess.run(['ssh-keygen', '-lf', '-'], input=lines[0] + '\n', capture_output=True,
                        text=True).stdout.split()
    got = fp[1] if len(fp) > 1 else ''
    print(f'VM A host key fingerprint (scanned): {got}')
    if got != a.vma_pin_hostkey:
        print(f'MISMATCH with reported {a.vma_pin_hostkey}; not pinned')
        return 1
    Path(a.vma_known_hosts).write_text(lines[0] + '\n')
    print(f'pinned to {a.vma_known_hosts}')
    return 0


def gate_selftest(a) -> int:
    """Acceptance: status must work; non-interface commands must be refused (exit 2)."""
    log = Path(a.results_root) / 'vma-selftest' / (datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '.jsonl')
    log.parent.mkdir(parents=True, exist_ok=True)
    g = make_gate(a, log)
    ok = True
    try:
        st = g.status()
        print('status OK:', json.dumps(st)[:300])
    except GateError as e:
        print('status FAILED:', e)
        ok = False
    for bad in ('ls', 'status; id', 'bash', 'prepare classical BAD_ID!', 'prepare tls13 run-abcdef',
                'post-check run-abcdef 2026 x 1', 'status && id'):
        rec = g.raw(bad, 30)
        good = rec['exit'] == 2
        ok &= good
        print(f'{"OK  " if good else "FAIL"} refused {bad!r}: exit {rec["exit"]}')
    print('selftest', 'PASSED' if ok else 'FAILED', '-> log', log)
    return 0 if ok else 1


def run_matrix_cmd(a, root: Path) -> int:
    plan = mx.load_plan(Path(a.matrix))
    a.duration, a.interval, a.gnb_variant = plan['duration_s'], plan['interval_s'], plan['gnb_variant']
    a.formal = plan['mode'] == 'formal'
    a.gnb_container = GNB_VARIANTS[a.gnb_variant]['container']
    mode = plan['mode']
    mlog = root / 'matrix-logs' / (Path(a.matrix).stem + '-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
    mlog.mkdir(parents=True, exist_ok=True)
    (mlog / 'plan.json').write_text(json.dumps(plan, indent=2))
    gate = make_gate(a, mlog / 'vma-calls.jsonl')

    def log(msg):
        line = f'{rt.utc_iso(datetime.datetime.now().timestamp())} {msg}'
        print(line, flush=True)
        with open(mlog / 'matrix.log', 'a') as f:
            f.write(line + '\n')

    def rep_dir_fn(e):
        return rep_dir(variant_root(root, plan['gnb_variant']), mode, e['profile'], e['ues'], e['rep'])

    def preflight_fn(e):
        b = copy.copy(a)
        b.profile, b.ues = e['profile'], e['ues']
        return preflight(b)

    def run_fn(e, run_id, prep):
        b = copy.copy(a)
        b.profile, b.ues = e['profile'], e['ues']
        cfg = build_cfg(b, mode, e['profile'], e['ues'], e['rep'], run_id)
        cfg['vma_prepare'] = prep
        d = rep_dir_fn(e) / run_id
        r = Runner(cfg, d)
        status = r.execute()
        pdu = sum('PDU Session establishment is successful' in l
                  for l in open(d / 'ue.log', errors='replace')) if (d / 'ue.log').exists() else 0
        return {'status': status, 'run_dir': str(d),
                't0_utc': rt.utc_iso(r.t0_wall) if r.t0_wall else rt.utc_iso(r.end_wall),
                'end_utc': rt.utc_iso(r.end_wall), 'pdu_ok_count': pdu}

    log(f'matrix {a.matrix} sha256 {plan["sha256"][:12]} entries {len(plan["entries"])} '
        f'mode {mode} gnb {plan["gnb_variant"]}')
    res = mx.run_matrix(plan, gate, rep_dir_fn, run_fn, preflight_fn, log, a.max_runs)
    (mlog / 'result.json').write_text(json.dumps(res, indent=2, default=str))
    if os.environ.get('SUDO_UID'):
        for p in [mlog.parent, mlog, *mlog.iterdir()]:
            os.chown(p, int(os.environ['SUDO_UID']), int(os.environ['SUDO_GID']))
    log(f'matrix stopped={res["stopped"]} completed_now={len(res["results"])} -> {mlog}')
    return 0 if res['stopped'] in (None, 'max_runs') else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--profile', choices=['classical', 'pqc', 'qkd', 'pqc-qkd'],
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
    g = ap.add_argument_group('matrix / VM A gate (docs/VMA-GATE-INTERFACE.md)')
    g.add_argument('--make-plan', metavar='OUT.json', help='write an ordered matrix plan and exit')
    g.add_argument('--ues-list', default='1,10,20,30,40,50,60,70,80,90,100')
    g.add_argument('--profiles', default='classical,pqc',
                   help='plan profiles: classical,pqc or all four '
                        '(classical,pqc,qkd,pqc-qkd; QKD profiles need gate >= 1.2)')
    g.add_argument('--conn-max-age-s', type=int, default=None,
                   help='SBI connection max age VM A must report in prepare (gate >= 1.2)')
    g.add_argument('--core-cpuset', default=None,
                   help='cpuset every core container (db + 10 NF) must have, e.g. 0-2 (gate >= 1.3)')
    g.add_argument('--qkdn-cpuset', default=None,
                   help='cpuset of the QKDN manager + 9 nodes, e.g. 3-5 (gate >= 1.3)')
    g.add_argument('--qkdn-min-link-bits', type=int, default=16384,
                   help='QKD runs start only when every KME link has at least this many bits')
    g.add_argument('--matrix', metavar='PLAN.json', help='run a plan with the VM A gate')
    g.add_argument('--max-runs', type=int, default=None, help='stop after this many runs')
    g.add_argument('--vma-user', default=None, help='VM A account running the gate')
    g.add_argument('--vma-key', default=None, help='default ~/.ssh/vmb_to_vma_latency')
    g.add_argument('--vma-known-hosts', default=None, help='default ~/.ssh/known_hosts_vma_gate')
    g.add_argument('--vma-pin-hostkey', metavar='SHA256:...', help='scan+compare+pin VM A host key')
    g.add_argument('--vma-selftest', action='store_true', help='acceptance test of the gate')
    a = ap.parse_args()
    root = Path(a.results_root)
    home = user_home()
    a.vma_key = a.vma_key or str(home / '.ssh/vmb_to_vma_latency')
    a.vma_known_hosts = a.vma_known_hosts or str(home / '.ssh/known_hosts_vma_gate')
    if a.gnb_container is None:
        a.gnb_container = GNB_VARIANTS[a.gnb_variant]['container']
    if a.list:
        list_runs(root)
        return 0
    if a.make_plan:
        ues = [int(x) for x in a.ues_list.split(',')]
        if any(not 1 <= n <= 100 for n in ues):
            ap.error('--ues-list values must be 1..100')
        if a.formal and a.duration != 300:
            ap.error('formal plan requires --duration 300')
        if not variant_allowed(a.gnb_variant, a.formal):
            ap.error(f'gNB variant {a.gnb_variant} not allowed in formal mode')
        if a.conn_max_age_s is not None and a.conn_max_age_s < 0:
            ap.error('--conn-max-age-s must be >= 0')
        if (a.core_cpuset is None) != (a.qkdn_cpuset is None):
            ap.error('--core-cpuset and --qkdn-cpuset go together')
        if a.formal and len(a.profiles.split(',')) == 4 and a.core_cpuset is None:
            ap.error('a formal four-profile plan needs --core-cpuset and --qkdn-cpuset')
        rp = None
        if a.core_cpuset is not None:
            if not all(re.fullmatch(r'[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*', x)
                       for x in (a.core_cpuset, a.qkdn_cpuset)):
                ap.error('cpuset must look like 0-2 or 0,1,2')
            rp = {'core_cpuset': a.core_cpuset, 'qkdn_cpuset': a.qkdn_cpuset,
                  'qkdn_running': 'all_profiles', 'qkdn_min_link_bits': a.qkdn_min_link_bits}
        try:
            plan = mx.make_plan(ues, a.repeats, a.duration, a.interval, a.gnb_variant,
                                'formal' if a.formal else 'trial',
                                tuple(a.profiles.split(',')), a.conn_max_age_s, rp)
        except ValueError as ex:
            ap.error(str(ex))
        Path(a.make_plan).write_text(json.dumps(plan, indent=2))
        print(f'plan: {len(plan["entries"])} runs, sha256 {plan["sha256"][:12]} -> {a.make_plan}')
        for e in plan['entries'][:8]:
            print(f'  {e["idx"]:3d} {e["profile"]:9s} N={e["ues"]:3d} rep{e["rep"]}')
        if len(plan['entries']) > 8:
            print('  ...')
        return 0
    if a.vma_pin_hostkey:
        return pin_hostkey(a)
    if a.vma_selftest:
        return gate_selftest(a)
    if a.matrix:
        if os.geteuid() != 0:
            ap.error('run with sudo')
        return run_matrix_cmd(a, root)
    if not a.profile or not a.ues:
        ap.error('--profile and --ues are required')
    if not 1 <= a.ues <= 100:
        ap.error('--ues must be 1..100')
    mode = 'formal' if a.formal else 'trial'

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
        cfg = build_cfg(a, mode, a.profile, a.ues, rep, run_id)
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
