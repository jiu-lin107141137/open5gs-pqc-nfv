"""One experiment run: gNB start -> UE container (-n N -t stagger) -> fixed
schedule of `deregister normal` triggers -> drain -> teardown -> outputs."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import core
from . import runtime as rt

RESET_PROCEDURE = [
    'VM B: previous run ended with deregister switch-off for every UE, UE container stopped, gNB stopped.',
    'VM A: saves evidence, checks cleanup, rebuilds the core with the requested TLS profile and verifies it.',
    'Operator confirms VM A readiness (--core-ready or interactive prompt).',
    'VM B: gNB container (same container/config) started fresh; NG Setup must succeed.',
    'VM B: NEW UE container per run (same image/config), nr-ue -n N -t stagger; '
    'all UEs power on from a fresh process (no carried-over UE/gNB context).',
    'Subscriptions and SQN are NOT reset (UE SQN-MS restarts at 0; first auth may resync).',
]
LIMITATIONS = [
    'No UE warm-up is not the same as fully cold TLS: after the core rebuild, NFs may already '
    'have SBI TLS connections (e.g. NRF registration); first attaches may reuse them.',
    'Latency uses UERANSIM internal log time (ms resolution, single VM B clock); Docker '
    'timestamps are receive times of the log line, not NAS event times.',
    'All UEs share one gNB and one gNB-AMF SCTP association. Without SCTP_NODELAY on the gNB '
    '(--gnb-variant standard / ctrl-off) a ~200 ms wait before InitialUEMessage is included and '
    'varies with N (SCTP control experiment 2026-11-18: caused by missing SCTP_NODELAY; the peer '
    'delayed-SACK part is inferred, VM A sysctl not varied). Nothing is subtracted in any variant.',
    'Initial-attach timing = UERANSIM -t power-on stagger plus cell search; its deviation is '
    'reported separately from trigger deviation.',
    'VM A and VM B share one physical host.',
    'gNB (primary series, --gnb-variant ctrl-on): self-built UERANSIM v3.2.7 nr-gnb with one local '
    'change, SCTP_NODELAY on the NGAP SCTP client socket. Chosen after the 2026-11-18 SCTP control '
    'experiment showed the ~200 ms wait comes from the default (no NODELAY). Absolute latencies are '
    'therefore not comparable with setups using UERANSIM defaults; compare profiles within a series.',
    '--profile is the operator-declared expectation; TLS profile evidence comes from VM A.',
]


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class AbortRun(Exception):
    pass


class Runner:
    def __init__(self, cfg: dict, run_dir: Path, log=print):
        self.cfg = cfg
        self.dir = run_dir
        self.log = log
        self.status = {'status': 'RUNNING', 'reason': ''}
        self.anomalies: list[str] = []
        self.anomaly_evt = threading.Event()
        self.tcpdump = None
        self.followers = []
        self.sampler = None
        self.ue_container = f'lat-ue-{cfg["run_id"]}'
        self.cli = None
        self.start_info = {}
        self.t0_wall = None
        self.end_wall = None

    # ------------------------------------------------------------ helpers
    def write_status(self, **kw):
        self.status.update(kw)
        self.status['updated_utc'] = rt.utc_iso(time.time())
        (self.dir / 'status.json').write_text(json.dumps(self.status, indent=2))

    def note(self, msg):
        line = f'{rt.utc_iso(time.time())} {msg}'
        self.log(line)
        with open(self.dir / 'runner.log', 'a') as f:
            f.write(line + '\n')

    # ------------------------------------------------------------ monitors
    def _env_thread(self, mon: rt.EnvMonitor, start_wall: float, stop: threading.Event):
        last_j = 0.0
        while not stop.wait(1.0):
            procs = {'tcpdump': self.tcpdump} if self.tcpdump else {}
            bad = mon.check(procs)
            if time.monotonic() - last_j > 15:
                last_j = time.monotonic()
                bad += [f'journal: {h}' for h in rt.journal_anomalies(start_wall)]
            if bad:
                self.anomalies.extend(bad)
                self.anomaly_evt.set()
                return

    # ------------------------------------------------------------ run
    def execute(self) -> str:
        c = self.cfg
        self.dir.mkdir(parents=True, exist_ok=False)
        self.write_status()
        meta = self.metadata_base()
        (self.dir / 'metadata.json').write_text(json.dumps(meta, indent=2))
        start_wall = time.time()
        stop_env = threading.Event()
        trackers, slots = {}, []
        t0_wall = t0_mono = None
        final, reason = 'EXEC_ERROR', 'unexpected termination'
        try:
            if c['pcap']:
                self.tcpdump = subprocess.Popen(
                    ['tcpdump', '-i', c['iface'], '--immediate-mode', '-U', '-w',
                     str(self.dir / 'ngap-gtpu.pcap'),
                     f'host {c["core_ip"]} and (sctp or udp port 2152)'],
                    stdout=subprocess.DEVNULL, stderr=open(self.dir / 'tcpdump.log', 'w'))
                time.sleep(1.0)
                if self.tcpdump.poll() is not None:
                    raise AbortRun('tcpdump failed to start')

            # ---- gNB fresh start
            st = rt.container_state(c['gnb_container'])
            if st.get('Running'):
                self.note('gNB was running; stopping for a fresh start')
                rt.run('docker', 'stop', c['gnb_container'], timeout=30)
            gnb_since = rt.utc_iso(time.time())
            rt.run('docker', 'start', c['gnb_container'])
            gf = rt.LogFollower(c['gnb_container'], self.dir / 'gnb.log', since=gnb_since)
            gf.start()
            self.followers.append(gf)
            deadline = time.monotonic() + c['ng_setup_timeout']
            ok = False
            marker = c.get('gnb_marker')
            marker_seen = marker is None
            while time.monotonic() < deadline and not ok:
                try:
                    line = gf.q.get(timeout=0.2)
                except Exception:
                    continue
                if '[SCTP-CTRL]' in line:
                    self.note(f'gNB: {line.strip()}')
                    if marker and marker in line:
                        marker_seen = True
                    elif marker:
                        raise AbortRun(f'gNB SCTP control mode mismatch: {line.strip()}')
                if 'NG Setup procedure is successful' in line:
                    if not marker_seen:
                        raise AbortRun('gNB SCTP control marker not seen before NG Setup')
                    ok = True
                elif '[error]' in line or 'NG Setup procedure is failed' in line:
                    raise AbortRun(f'gNB error before NG Setup: {line}')
            if not ok:
                raise AbortRun('NG Setup not successful within timeout')
            self.note('gNB NG Setup successful')

            # ---- UE container (new per run)
            imsis = core.imsi_list(c['base_imsi'], c['ues'])
            stagger_ms = int(c['interval'] * 1000 // c['ues'])
            stagger = stagger_ms / 1000.0
            args = ['docker', 'create', '--name', self.ue_container,
                    '--network', c['ue_network'], '--cap-add', 'NET_ADMIN',
                    '--device', '/dev/net/tun',
                    '-v', f'{c["ue_config"]}:/UERANSIM/config/ue.yaml:ro',
                    c['ue_image'], '-c', '/UERANSIM/config/ue.yaml', '-n', str(c['ues'])]
            if c['ues'] > 1:
                args += ['-t', str(stagger_ms)]
            rt.run(*args)

            env = rt.EnvMonitor(c['iface'], c['vmb_ip'], c['ue_bridge'], c['ue_bridge_ip'],
                                [c['gnb_container']])
            call_wall = time.time()
            rt.run('docker', 'start', self.ue_container)
            ret_wall = time.time()
            uf = rt.LogFollower(self.ue_container, self.dir / 'ue.log')
            uf.start()
            self.followers.append(uf)
            env.containers.append(self.ue_container)
            ue_pid = rt.inspect(self.ue_container)['State']['Pid']
            gnb_pid = rt.inspect(c['gnb_container'])['State']['Pid']
            cli = None
            for _ in range(2500):
                try:
                    cli = rt.UeCli(ue_pid)
                    break
                except RuntimeError:
                    time.sleep(0.002)
            if cli is None:
                raise AbortRun('UE CLI proc-table not available')
            # T0 = proc-table write time: nr-ue writes it immediately before the
            # -t start loop, so UE i (in proc-table order) powers on at T0 + i*stagger.
            t0_wall = rt.proc_table_mtime(ue_pid)
            t0_mono = time.monotonic() - (time.time() - t0_wall)
            nodes = cli.node_order
            if sorted(nodes) != sorted(imsis):
                raise AbortRun(f'UE nodes mismatch: {nodes[:3]}... expected {imsis[:3]}...')
            imsis = list(nodes)          # schedule index = actual start order
            self.start_info = {
                'docker_start_call_utc': rt.utc_iso(call_wall),
                'docker_start_return_utc': rt.utc_iso(ret_wall),
                'proc_table_written_utc_T0': rt.utc_iso(t0_wall),
                'start_order': nodes,
                'note': 'UERANSIM -n/-t starts UEs in unordered_map order (not IMSI order); '
                        'proc-table lists the same order; schedule index follows it.'}
            if time.time() - t0_wall > 5.0:      # first trigger is at >= T0 + interval
                raise AbortRun('proc-table detected > 5 s after process start')
            cli.open_async(nodes)
            self.cli = cli
            self.note(f'T0 {rt.utc_iso(t0_wall)} (proc-table written; docker start call '
                      f'{rt.utc_iso(call_wall)}) N={c["ues"]} stagger {stagger_ms} ms '
                      f'order {[n[-3:] for n in nodes]}')

            self.sampler = rt.ResourceSampler(self.dir / 'resources.csv',
                                              {'nr_ue': ue_pid, 'nr_gnb': gnb_pid})
            self.sampler.start()
            threading.Thread(target=self._env_thread, args=(env, start_wall, stop_env),
                             daemon=True).start()

            slots = core.build_slots(imsis, t0_mono, t0_wall, stagger, c['interval'],
                                     c['duration'])
            trackers = {u: core.UeTracker(u, c['timeouts']) for u in imsis}
            for s in slots:
                if s.k == 0:
                    tr = trackers[s.ue]
                    f = tr.open_flow('initial', 0, s.planned_wall, s.planned_wall)
                    s.status, s.reason = 'executed', 'power-on via nr-ue -t stagger'
                    s.actual_wall, s.actual_mono, s.flow_id = s.planned_wall, s.planned_mono, f.flow_id
            self.write_status(t0_utc=rt.utc_iso(t0_wall))

            pending = [s for s in slots if s.k > 0]
            awaiting = {}
            end_mono = t0_mono + c['duration']
            drain_end = end_mono + c['timeouts']['drain_s']
            idx = 0
            while True:
                if self.anomaly_evt.is_set():
                    raise AbortRun('environment anomaly: ' + '; '.join(self.anomalies))
                # consume UE log lines
                while True:
                    try:
                        line = uf.q.get_nowait()
                    except Exception:
                        break
                    ev = core.parse_line(line, imsis[0])
                    if ev and ev.ue in trackers:
                        trackers[ev.ue].feed(ev)
                # CLI replies (async)
                while True:
                    try:
                        node, rm, ok, text = cli.replies.get_nowait()
                    except Exception:
                        break
                    lst = awaiting.get(node)
                    if not lst:
                        continue
                    sl = lst.pop(0)
                    sl.cli_rtt_ms = (rm - sl.actual_mono) * 1000.0
                    sl.cli_reply = ('' if ok else 'ERROR: ') + text[:120]
                    if not ok:
                        cf = trackers[node].cur
                        if cf is not None and cf.flow_id == sl.flow_id and not cf.done:
                            cf.result, cf.result_detail = 'failed', 'cli_error'
                now_m, now_w = time.monotonic(), time.time()
                for tr in trackers.values():
                    tr.check_deadlines(now_w)
                # due triggers
                while idx < len(pending) and pending[idx].planned_mono <= now_m:
                    s = pending[idx]
                    idx += 1
                    tr = trackers[s.ue]
                    late = time.monotonic() - s.planned_mono
                    if late > c['max_trigger_lateness']:
                        s.status, s.reason = 'skipped', 'trigger_late'
                        continue
                    if not tr.ready:
                        cur = tr.cur
                        s.status = 'skipped'
                        s.reason = 'ue_not_recovered' + (
                            f':{cur.result}:{cur.result_detail}' if cur and cur.done and
                            cur.result != 'success' else
                            (':flow_in_progress' if cur and not cur.done else ''))
                        continue
                    sw, sm = cli.send(s.ue, 'deregister normal')
                    s.actual_wall, s.actual_mono = sw, sm
                    f = tr.open_flow('rereg', s.k, s.planned_wall, sw)
                    s.status, s.flow_id = 'executed', f.flow_id
                    awaiting.setdefault(s.ue, []).append(s)
                if now_m >= end_mono and idx >= len(pending):
                    if all(t.cur is None or t.cur.done for t in trackers.values()):
                        break
                    if now_m >= drain_end:
                        for t in trackers.values():
                            t.close_for_drain('drain_deadline')
                        break
                time.sleep(0.002)
            self.note('schedule finished; drain complete')
            final = 'COMPLETED'
            reason = ''
        except KeyboardInterrupt:
            final, reason = 'INTERRUPTED', 'user interrupt (Ctrl+C)'
        except AbortRun as e:
            final, reason = 'EXEC_ANOMALY', str(e)
        except Exception as e:  # noqa: BLE001
            final, reason = 'EXEC_ERROR', f'{type(e).__name__}: {e}'
        finally:
            stop_env.set()
            if final != 'COMPLETED':
                for t in trackers.values():
                    t.close_for_drain(final.lower())
                for s in slots:
                    if s.status == 'pending':
                        s.status, s.reason = 'skipped', f'run_{final.lower()}'
            self.note(f'run status {final} {reason}')
            if self.cli is not None:
                self.cli.close()
            self.teardown(trackers)
            self.end_wall = time.time()        # cleanup complete
            self.t0_wall = t0_wall
            j = rt.journal_anomalies(start_wall)
            if j and final == 'COMPLETED':
                final, reason = 'ENV_ANOMALY', 'journal: ' + j[0]
            self.anomalies += [f'journal: {x}' for x in j]
            self.write_outputs(meta, slots, trackers, t0_wall, final, reason)
        return final

    # ------------------------------------------------------------ teardown
    def teardown(self, trackers):
        c = self.cfg
        try:
            st = rt.container_state(self.ue_container)
            if st.get('Running'):
                try:
                    cli = rt.UeCli(st['Pid'])
                    for ue in trackers:
                        cli.command(ue, 'deregister switch-off', timeout=1.0)
                except Exception as e:  # noqa: BLE001
                    self.note(f'switch-off via CLI failed: {e}')
                deadline = time.monotonic() + c['switch_off_wait']
                while time.monotonic() < deadline and rt.container_state(
                        self.ue_container).get('Running'):
                    time.sleep(0.2)
                if rt.container_state(self.ue_container).get('Running'):
                    self.note('UE container still running after switch-off; docker stop')
                    rt.run('docker', 'stop', self.ue_container, timeout=30, check=False)
            if rt.container_state(c['gnb_container']).get('Running'):
                rt.run('docker', 'stop', c['gnb_container'], timeout=30, check=False)
        finally:
            time.sleep(2.0)
            for f in self.followers:
                f.stop()
            if self.sampler:
                self.sampler.stop()
            if self.tcpdump and self.tcpdump.poll() is None:
                self.tcpdump.send_signal(signal.SIGINT)
                try:
                    self.tcpdump.wait(10)
                except subprocess.TimeoutExpired:
                    self.tcpdump.kill()
            self.note('teardown done (UE switch-off/stop, gNB stop, capture closed)')

    # ------------------------------------------------------------ outputs
    def metadata_base(self) -> dict:
        c = self.cfg
        root = Path(c['repo_root'])
        git = lambda *a: rt.run('git', '-C', str(root), *a, check=False).strip()
        img = lambda n: rt.run('docker', 'image', 'inspect', '-f', '{{.Id}}', n).strip()
        mem = Path('/proc/meminfo').read_text().split('\n')[0]
        return {
            'run_id': c['run_id'], 'mode': c['mode'], 'repeat_index': c['repeat'],
            'gnb_variant': c.get('gnb_variant', 'standard'),
            'gnb_series': c.get('gnb_series'),
            'gnb_build': c.get('gnb_build'),
            'profile_declared': c['profile'],
            'profile_source': 'operator-declared on VM B; TLS evidence must come from VM A',
            'ues': c['ues'], 'base_imsi': c['base_imsi'],
            'imsi_range': [core.imsi_list(c['base_imsi'], c['ues'])[0],
                           core.imsi_list(c['base_imsi'], c['ues'])[-1]],
            'duration_s': c['duration'], 'interval_s': c['interval'],
            'stagger_ms': int(c['interval'] * 1000 // c['ues']),
            'warmup': 'none', 'timeouts_s': c['timeouts'],
            'max_trigger_lateness_s': c['max_trigger_lateness'],
            'schedule_gate': {'metric': 'UE-log Starting de-registration minus planned, p99, '
                                        'all executed triggers', 'threshold_ms': c['gate_p99_ms'],
                                        'note': 'decided 2026-11-18: 50 ms fixed; failing gate is '
                                                'recorded and flagged, run stays valid'},
            'nas_timer_classes': core.TIMER_CLASS,
            'git': {'commit': git('rev-parse', 'HEAD'),
                    'dirty': bool(git('status', '--porcelain')),
                    'status_porcelain': git('status', '--porcelain')},
            'tool_sha256': {p.name: sha256(p) for p in sorted(Path(__file__).parent.glob('*.py'))},
            'images': {'ue': {'ref': c['ue_image'], 'id': img(c['ue_image']),
                              'patches': ['docker/ueransim-fix/rereg-release.patch',
                                          'docker/ueransim-fix/startup-plmn-guard.patch']
                              if 'startup' in c['ue_image'] else
                              ['docker/ueransim-fix/rereg-release.patch']},
                       'gnb': {'ref': rt.inspect(c['gnb_container'])['Config']['Image'],
                               'id': rt.inspect(c['gnb_container'])['Image']}},
            'configs_sha256': {'ue': sha256(Path(c['ue_config'])),
                               'gnb_mount': [m['Source'] for m in
                                             rt.inspect(c['gnb_container'])['Mounts']]},
            'network': {'vmb_ip': c['vmb_ip'], 'core_ip': c['core_ip'],
                        'ue_network': c['ue_network'], 'ue_bridge': c['ue_bridge'],
                        'gnb_network': 'host',
                        'ip_addr': rt.run('ip', '-4', '-br', 'addr', check=False)},
            'vm_resources': {'nproc': os.cpu_count(), 'mem': mem},
            'time_sync': rt.run('timedatectl', 'show', check=False).splitlines(),
            'reset_procedure': RESET_PROCEDURE,
            'limitations': LIMITATIONS,
            'pcap': bool(c['pcap']),
            'started_utc': rt.utc_iso(time.time()),
        }

    def write_outputs(self, meta, slots, trackers, t0_wall, final, reason):
        c = self.cfg
        iso = rt.utc_iso
        flows = [f for t in trackers.values() for f in t.flows]
        if t0_wall is not None:
            with open(self.dir / 'schedule.csv', 'w', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(['ue', 'ue_index', 'k', 'planned_utc', 'actual_send_utc',
                            'lateness_ms', 'cli_rtt_ms', 'status', 'reason', 'flow_id',
                            'ue_dereg_start_utc', 'ue_dereg_start_minus_planned_ms', 'cli_reply', 'planned_during_startup_loop'])
                byid = {f.flow_id: f for f in flows}
                st = int(c['interval'] * 1000 // c['ues']) / 1000.0
                loop_end = core.startup_loop_end(trackers, st)
                for s in slots:
                    f = byid.get(s.flow_id)
                    ds = f.dereg_start if f and s.k > 0 else None
                    w.writerow([s.ue, s.ue_index, s.k, iso(s.planned_wall),
                                iso(s.actual_wall) if s.actual_wall and s.k > 0 else '',
                                f'{(s.actual_mono - s.planned_mono) * 1000:.3f}'
                                if s.actual_mono and s.k > 0 else '',
                                f'{s.cli_rtt_ms:.3f}' if s.cli_rtt_ms is not None else '',
                                s.status, s.reason, s.flow_id,
                                iso(ds) if ds else '',
                                f'{(ds - s.planned_wall) * 1000:.1f}' if ds else '',
                                s.cli_reply,
                                int(bool(s.k > 0 and loop_end and s.planned_wall < loop_end))])
            with open(self.dir / 'registrations.csv', 'w', newline='') as fh:
                w = csv.DictWriter(fh, fieldnames=core.FLOW_FIELDS)
                w.writeheader()
                for f in sorted(flows, key=lambda x: (x.planned_wall, x.ue)):
                    w.writerow(core.flow_row(f, t0_wall, c['duration'], iso))
            with open(self.dir / 'attempts.csv', 'w', newline='') as fh:
                w = csv.writer(fh)
                w.writerow(['flow_id', 'ue', 'attempt_no', 'request_utc', 'cause',
                            'flow_result', 'flow_result_detail'])
                for f in flows:
                    for i, (t, cause) in enumerate(f.attempts, 1):
                        w.writerow([f.flow_id, f.ue, i, iso(t), cause, f.result,
                                    f.result_detail])
            stagger = int(c['interval'] * 1000 // c['ues']) / 1000.0
            summ = core.summarize(slots, flows, t0_wall, c['duration'], trackers, stagger,
                                  c['gate_p99_ms'])
            summ['vmb_cpu_busy_max_pct'] = self.sampler.max_cpu if self.sampler else None
        else:
            summ = {'note': 'run aborted before T0; no schedule'}
        summ['run_status'] = final
        summ['run_status_reason'] = reason
        summ['valid_for_formal_analysis'] = (final == 'COMPLETED' and c['mode'] == 'formal')
        (self.dir / 'summary.json').write_text(json.dumps(summ, indent=2, default=str))
        meta['finished_utc'] = iso(time.time())
        meta['t0_utc'] = iso(t0_wall) if t0_wall else None
        meta['window_utc'] = [iso(t0_wall), iso(t0_wall + c['duration'])] if t0_wall else None
        meta['anomalies'] = self.anomalies
        meta['ue_container'] = self.ue_container
        meta['ue_start'] = self.start_info
        meta['cleanup_done_utc'] = iso(self.end_wall) if self.end_wall else None
        if c.get('vma_prepare') is not None:
            meta['vma_prepare'] = c['vma_prepare']
        (self.dir / 'metadata.json').write_text(json.dumps(meta, indent=2, default=str))
        self.write_status(status=final, reason=reason)
        if os.geteuid() == 0 and os.environ.get('SUDO_UID'):
            uid, gid = int(os.environ['SUDO_UID']), int(os.environ['SUDO_GID'])
            root = Path(self.cfg['repo_root']) / 'validation-results'
            parents = [q for q in self.dir.parents if root in q.parents]
            for p in [*parents, self.dir, *self.dir.iterdir()]:
                os.chown(p, uid, gid)
