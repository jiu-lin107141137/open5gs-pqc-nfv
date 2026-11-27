"""End-to-end runner simulation with a fake UERANSIM (no Docker, no VM A)."""
import _thread
import csv
import datetime as dt
import json
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from latency import core, runner, runtime  # noqa: E402

UE_C = None  # set per test


def line(ue, msg, level='debug', multi=True):
    t = dt.datetime.now(dt.timezone.utc)
    uets = t.strftime('%Y-%m-%d %H:%M:%S.') + f'{t.microsecond // 1000:03d}'
    lg = f'{ue.removeprefix("imsi-")}|nas' if multi else 'nas'
    return f'{t.strftime("%Y-%m-%dT%H:%M:%S.%f")}000Z [{uets}] [{lg}] [{level}] {msg}'


class FakeWorld:
    def __init__(self, n, reg_latency=None, never_accept=None, anomaly_at=None):
        self.n = n
        self.imsis = core.imsi_list('imsi-001011234567891', n)
        self.reg_latency = reg_latency or {}        # ue_index -> seconds
        self.never_accept = never_accept or set()    # (ue_index, flow_no)
        self.anomaly_at = anomaly_at
        self.queues = {}
        self.running = {'gnb-vmb': False}
        self.flow_no = {u: 0 for u in self.imsis}
        self.off = set()
        self.t_start = None
        self.start_wall = None
        self.order = list(reversed(self.imsis))   # like unordered_map: not IMSI order

    # -- emission helpers
    def emit(self, container, text):
        q = self.queues.get(container)
        if q is not None:
            q.put(text)

    def later(self, delay, fn):
        threading.Timer(delay, fn).start()

    def register(self, ue, after_dereg):
        i = self.imsis.index(ue)
        no = self.flow_no[ue]
        self.flow_no[ue] += 1
        lat = self.reg_latency.get(i, 0.05)
        c = UE_C
        multi = self.n > 1
        self.emit(c, line(ue, 'Sending Initial Registration', multi=multi))
        if (i, no) in self.never_accept:
            return

        def acc():
            if ue in self.off:
                return
            self.emit(c, line(ue, 'Registration accept received', multi=multi))
            self.emit(c, line(ue, 'Initial Registration is successful', 'info', multi))
            self.later(0.02, lambda: self.emit(
                c, line(ue, 'PDU Session establishment is successful PSI[1]', 'info', multi)))
        self.later(lat, acc)

    # -- fake runtime API
    def run(self, *args, timeout=15, check=True):
        a = list(args)
        if a[:2] == ['docker', 'start']:
            name = a[2]
            self.running[name] = True
            if name == 'gnb-vmb':
                self.later(0.1, lambda: self.emit('gnb-vmb', '2026-01-01T00:00:00Z [x] [ngap] '
                                                  '[info] NG Setup procedure is successful'))
            else:
                self.t_start = time.monotonic()
                self.start_wall = time.time()
                for i, ue in enumerate(self.order):
                    self.later(0.05 + i * runner_stagger(self.n),
                               lambda ue=ue: self.register(ue, False))
            return ''
        if a[:2] == ['docker', 'stop']:
            self.running[a[2]] = False
            return ''
        if a[:3] == ['docker', 'image', 'inspect']:
            return 'sha256:fake\n'
        return ''

    def container_state(self, name):
        return {'Running': self.running.get(name, False), 'Pid': 4242, 'ExitCode': 0}

    def inspect(self, name):
        return {'State': self.container_state(name), 'Image': 'sha256:fake',
                'Config': {'Image': 'fake'}, 'Mounts': [{'Source': '/x'}]}


INTERVAL = 1.0


def runner_stagger(n):
    return int(INTERVAL * 1000 // n) / 1000.0


def install(world):
    global UE_C
    orig = {k: getattr(runtime, k) for k in
            ('run', 'container_state', 'inspect', 'LogFollower', 'UeCli', 'EnvMonitor',
             'ResourceSampler', 'journal_anomalies', 'proc_table_mtime')}

    class LF:
        def __init__(self, container, path, since=None):
            self.q = queue.Queue()
            world.queues[container] = self.q

        def start(self):
            pass

        def stop(self):
            pass

    class Cli:
        def __init__(self, pid):
            self.node_order = list(world.order)
            self.replies = queue.Queue()

        def nodes(self):
            return list(world.order)

        def open_async(self, nodes):
            pass

        def close(self):
            pass

        def send(self, node, cmd):
            sw, sm = time.time(), time.monotonic()
            self._do(node, cmd)
            self.replies.put((node, time.monotonic() + 0.001, True, 'ok'))
            return sw, sm

        def command(self, node, cmd, timeout=2.0):
            sw, sm = time.time(), time.monotonic()
            self._do(node, cmd)
            return True, '', sw, sm, time.monotonic()

        def _do(self, node, cmd):
            multi = world.n > 1
            if cmd == 'deregister normal':
                def d():
                    world.emit(UE_C, line(node, 'Starting de-registration procedure due to [x]',
                                          multi=multi))
                    world.emit(UE_C, line(node, '[REREG-GATE] Waiting for old RRC release',
                                          multi=multi))
                    world.emit(UE_C, line(node, 'De-registration is successful', 'info', multi))
                    world.emit(UE_C, line(node, '[REREG-GATE] Old RRC release handled',
                                          multi=multi))
                    world.register(node, True)
                world.later(0.01, d)
            elif cmd == 'deregister switch-off':
                world.off.add(node)
                if len(world.off) == world.n:
                    world.running[UE_C] = False

    class Env:
        def __init__(self, *a, **k):
            self.containers = []
            self.t = time.monotonic()

        def check(self, procs=None):
            if world.anomaly_at and time.monotonic() - self.t > world.anomaly_at:
                return ['ens33 lost 192.168.203.130 (simulated)']
            return []

    class RS:
        max_cpu = 1.0

        def __init__(self, *a, **k):
            pass

        def start(self):
            pass

        def stop(self):
            pass

    runtime.run = world.run
    runtime.container_state = world.container_state
    runtime.inspect = world.inspect
    runtime.LogFollower = LF
    runtime.UeCli = Cli
    runtime.EnvMonitor = Env
    runtime.ResourceSampler = RS
    runtime.journal_anomalies = lambda since: []
    runtime.proc_table_mtime = lambda pid: world.start_wall + 0.03  # process start precedes first REQ
    return orig


def make_cfg(n, duration, tmp, **to):
    timeouts = dict(core.DEFAULT_TIMEOUTS)
    timeouts.update(to)
    cfgfile = Path(tmp) / 'ue.yaml'
    cfgfile.write_text('x')
    rid = f'sim-n{n}-{time.time_ns()}'
    global UE_C
    UE_C = f'lat-ue-{rid}'
    return {
        'run_id': rid, 'mode': 'trial', 'repeat': 1, 'profile': 'classical', 'ues': n,
        'duration': duration, 'interval': INTERVAL, 'base_imsi': 'imsi-001011234567891',
        'ue_config': str(cfgfile), 'ue_image': 'ue', 'gnb_container': 'gnb-vmb',
        'ue_network': 'net', 'ue_bridge': 'br', 'ue_bridge_ip': '10.200.0.1',
        'iface': 'ens33', 'vmb_ip': '192.168.203.130', 'core_ip': '192.168.203.131',
        'pcap': False, 'max_trigger_lateness': 0.5, 'gate_p99_ms': 50.0,
        'timeouts': timeouts, 'ng_setup_timeout': 5.0, 'switch_off_wait': 2.0,
        'repo_root': tmp,
    }


def read_csv(p):
    with open(p) as f:
        return list(csv.DictReader(f))


class RunnerSim(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        for k, v in self.orig.items():
            setattr(runtime, k, v)

    def go(self, world, n, duration, **to):
        self.orig = install(world)
        cfg = make_cfg(n, duration, self.tmp, **to)
        d = Path(self.tmp) / cfg['run_id']
        st = runner.Runner(cfg, d, log=lambda *_: None).execute()
        return st, d

    def test_normal_completed(self):
        st, d = self.go(FakeWorld(3), 3, 4.0)
        self.assertEqual(st, 'COMPLETED')
        sch = read_csv(d / 'schedule.csv')
        self.assertEqual(len(sch), 12)                      # 3 UE x 4 slots
        self.assertTrue(all(r['status'] == 'executed' for r in sch))
        self.assertTrue(all(r['cli_rtt_ms'] for r in sch if r['k'] != '0'))
        meta = json.loads((d / 'metadata.json').read_text())
        self.assertEqual(meta['ue_start']['start_order'][0], 'imsi-001011234567893')
        # schedule index follows start order: first-started UE has index 0
        first = [r for r in sch if r['ue_index'] == '0']
        self.assertTrue(all(r['ue'].endswith('893') for r in first))
        regs = read_csv(d / 'registrations.csv')
        self.assertEqual(len(regs), 12)
        for r in regs:   # initial request close to its planned power-on
            if r['kind'] == 'initial':
                off = (dt.datetime.fromisoformat(r['first_request_utc']) -
                       dt.datetime.fromisoformat(r['planned_utc'])).total_seconds()
                self.assertLess(abs(off), 0.1)
        self.assertTrue(all(r['result'] == 'success' for r in regs))
        self.assertTrue(all(40 <= float(r['latency_ms']) <= 200 for r in regs))
        summ = json.loads((d / 'summary.json').read_text())
        self.assertEqual(summ['window_all']['flows'], 12)
        self.assertEqual(summ['window_initial']['flows'], 3)
        self.assertLess(summ['schedule']['trigger_lateness_ms']['p99'], 50)
        self.assertEqual(json.loads((d / 'status.json').read_text())['status'], 'COMPLETED')
        for f in ('metadata.json', 'attempts.csv', 'runner.log'):
            self.assertTrue((d / f).exists(), f)

    def test_slow_ue_skips_not_postponed(self):
        st, d = self.go(FakeWorld(2, reg_latency={1: 1.5}), 2, 4.0)
        self.assertEqual(st, 'COMPLETED')
        sch = [r for r in read_csv(d / 'schedule.csv') if r['ue'].endswith('892')]
        skipped = [r for r in sch if r['status'] == 'skipped']
        self.assertTrue(skipped)
        self.assertTrue(all(r['reason'].startswith('ue_not_recovered') for r in skipped))
        # executed triggers keep their own planned times (no drift)
        for r in sch:
            if r['status'] == 'executed' and r['k'] != '0':
                self.assertLess(abs(float(r['lateness_ms'])), 50)
        regs = [r for r in read_csv(d / 'registrations.csv') if r['ue'].endswith('892')]
        self.assertTrue(all(float(r['latency_ms']) > 1400 for r in regs if r['latency_ms']))

    def test_timeout_and_skip_reason(self):
        w = FakeWorld(1, never_accept={(0, 1)})
        st, d = self.go(w, 1, 5.0, registration_s=1.2)
        self.assertEqual(st, 'COMPLETED')
        regs = read_csv(d / 'registrations.csv')
        to = [r for r in regs if r['result'] == 'timeout']
        self.assertEqual(len(to), 1)
        self.assertEqual(to[0]['result_detail'], 'registration_timeout')
        self.assertEqual(to[0]['latency_ms'], '')
        sch = read_csv(d / 'schedule.csv')
        self.assertTrue(any('timeout:registration_timeout' in r['reason'] or
                            'flow_in_progress' in r['reason'] for r in sch))
        summ = json.loads((d / 'summary.json').read_text())
        self.assertEqual(summ['window_all']['no_accept'], 1)

    def test_drain_deadline_marks_incomplete(self):
        w = FakeWorld(1, reg_latency={0: 0.05})
        w.never_accept = {(0, 3)}                 # last flow (k=3) never completes
        st, d = self.go(w, 1, 4.0, drain_s=0.5, registration_s=30)
        self.assertEqual(st, 'COMPLETED')
        regs = read_csv(d / 'registrations.csv')
        self.assertEqual(regs[-1]['result'], 'incomplete')
        self.assertEqual(regs[-1]['result_detail'], 'drain_deadline')

    def test_env_anomaly_aborts_and_keeps_outputs(self):
        st, d = self.go(FakeWorld(2, anomaly_at=1.5), 2, 5.0)
        self.assertEqual(st, 'EXEC_ANOMALY')
        sch = read_csv(d / 'schedule.csv')
        self.assertTrue(any(r['reason'] == 'run_exec_anomaly' for r in sch))
        meta = json.loads((d / 'metadata.json').read_text())
        self.assertTrue(meta['anomalies'])
        summ = json.loads((d / 'summary.json').read_text())
        self.assertFalse(summ['valid_for_formal_analysis'])

    def test_ctrl_c(self):
        threading.Timer(1.5, _thread.interrupt_main).start()
        st, d = self.go(FakeWorld(1), 1, 5.0)
        self.assertEqual(st, 'INTERRUPTED')
        self.assertEqual(json.loads((d / 'status.json').read_text())['status'], 'INTERRUPTED')
        self.assertTrue((d / 'registrations.csv').exists())


if __name__ == '__main__':
    unittest.main()
