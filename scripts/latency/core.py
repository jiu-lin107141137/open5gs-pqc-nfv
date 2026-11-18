"""Pure logic for the UE registration-latency experiment (no Docker / no I/O).

Definitions (frozen per run in metadata.json):
  flow      one registration cycle of one UE: either the first attach after
            UE power-on (kind=initial) or deregister-normal -> automatic
            re-registration (kind=rereg).
  attempt   one `Sending Initial Registration` inside a flow (retries add
            attempts; latency always starts at the FIRST attempt).
  latency   UE-internal log time of `Registration accept received` minus
            UE-internal log time of the flow's first `Sending Initial
            Registration`.  Millisecond resolution (UERANSIM spdlog).
            Nothing is subtracted (the ~200 ms SCTP wait stays included).
  window    a flow is in-window iff its first Request time is in
            [T0, T0 + duration).
"""
from __future__ import annotations

import datetime as _dt
import math
import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- timeouts
DEFAULT_TIMEOUTS = {
    # trigger sent -> 'De-registration is successful' (T3521 = 15 s)
    'dereg_s': 15.0,
    # power-on -> first Registration Request (cell search ~2.5 s cycles)
    'initial_request_s': 30.0,
    # first Request -> Accept + 'Initial Registration is successful'
    # (covers T3510 15 s + T3511 10 s + one more attempt)
    'registration_s': 40.0,
    # Registration success -> 'PDU Session establishment is successful'
    # (T3580 = 16 s)
    'pdu_s': 20.0,
    # after T0+duration: max wait for in-flight flows
    'drain_s': 60.0,
}

# NAS timer classification (recorded, never an automatic run failure)
TIMER_CLASS = {
    3510: 'retry:registration-attempt-timeout',
    3511: 'retry:t3511-reattempt',
    3502: 'failure:t3502-backoff',
    3521: 'dereg:retransmit',
    3512: 'periodic:t3512-unexpected-in-window',
    3580: 'retry:pdu-establishment-timer',
    3346: 'failure:congestion-backoff',
}


def timer_class(code: int) -> str:
    return TIMER_CLASS.get(code, 'other')


# ---------------------------------------------------------------- parsing
LINE_RE = re.compile(
    r'^(?P<dts>\S+Z) \[(?P<uets>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})\] '
    r'\[(?P<logger>[^\]]+)\] \[(?P<level>\w+)\] (?P<msg>.*)$')

EVENT_PATTERNS = [
    ('REQ', re.compile(r'^Sending Initial Registration$')),
    ('REQ_CAUSE', re.compile(r'^Initial registration required due to \[(?P<cause>[^\]]+)\]')),
    ('ACCEPT', re.compile(r'^Registration accept received$')),
    ('ACCEPT_IGNORED', re.compile(r'^Registration Accept ignored')),
    ('REG_OK', re.compile(r'^Initial Registration is successful$')),
    ('REG_FAIL', re.compile(r'^Initial Registration failed \[(?P<cause>[^\]]*)\]')),
    ('REG_REJECT_ABN', re.compile(r'^Handling Registration Reject abnormal case')),
    ('TIMER', re.compile(r'^NAS timer\[(?P<code>\d+)\] expired \[(?P<count>\d+)\]')),
    ('DEREG_START', re.compile(r'^Starting de-registration procedure due to')),
    ('DEREG_RETX', re.compile(r'^Retransmitting De-registration Request')),
    ('DEREG_OK', re.compile(r'^De-registration is successful$')),
    ('GATE_WAIT', re.compile(r'^\[REREG-GATE\] Waiting')),
    ('GATE_RELEASE', re.compile(r'^\[REREG-GATE\] Old RRC release handled')),
    ('GATE_TIMEOUT', re.compile(r'^\[REREG-GATE\] No RRC release')),
    ('PDU_OK', re.compile(r'^PDU Session establishment is successful')),
    ('PDU_REJECT', re.compile(r'^PDU Session Establishment Reject received')),
    ('TUN_UP', re.compile(r'^Connection setup for PDU session\[\d+\] is successful, '
                          r'TUN interface\[(?P<tun>[^,]+), (?P<ip>[^\]]+)\]')),
    ('RLF', re.compile(r'^Radio link failure detected')),
    ('RRC_FAIL', re.compile(r'^RRC Establishment failure')),
    ('NO_CELL', re.compile(r'^PLMN selection failure, no cells in coverage')),
    ('SWITCH_OFF', re.compile(r'^UE device is switching off')),
    ('POWER_ON', re.compile(r'^UE switches to state \[MM-DEREGISTERED/PLMN-SEARCH\]')),
    ('LIMITED', re.compile(r'^UE switches to state \[MM-DEREGISTERED/LIMITED-SERVICE\]')),
]


@dataclass
class Event:
    ue: str            # imsi-xxxxxxxxxxxxxxx
    kind: str
    t: float           # UE-internal log time, epoch seconds (UTC, ms res.)
    dts: str           # docker receive timestamp (string, ns)
    level: str
    msg: str
    data: dict = field(default_factory=dict)


def parse_uets(s: str) -> float:
    return _dt.datetime.strptime(s, '%Y-%m-%d %H:%M:%S.%f').replace(
        tzinfo=_dt.timezone.utc).timestamp()


def parse_line(line: str, default_ue: str) -> Event | None:
    m = LINE_RE.match(line)
    if not m:
        return None
    logger = m['logger']
    ue = default_ue
    if '|' in logger:
        ue = 'imsi-' + logger.split('|', 1)[0] if not logger.startswith('imsi-') \
            else logger.split('|', 1)[0]
    msg = m['msg']
    for kind, rx in EVENT_PATTERNS:
        mm = rx.search(msg)
        if mm:
            return Event(ue, kind, parse_uets(m['uets']), m['dts'], m['level'], msg,
                         mm.groupdict())
    if m['level'] in ('error', 'critical'):
        return Event(ue, 'ERROR', parse_uets(m['uets']), m['dts'], m['level'], msg)
    return None


# ---------------------------------------------------------------- schedule
def imsi_list(base_imsi: str, n: int) -> list[str]:
    """15-digit strings, leading zeros kept (UERANSIM -n increments)."""
    digits = base_imsi.removeprefix('imsi-')
    width = len(digits)
    return [f'imsi-{int(digits) + i:0{width}d}' for i in range(n)]


@dataclass
class Slot:
    ue: str
    ue_index: int
    k: int               # 0 = initial (power-on), >=1 = deregister trigger
    planned_mono: float
    planned_wall: float
    status: str = 'pending'   # executed | skipped
    reason: str = ''
    actual_wall: float | None = None
    actual_mono: float | None = None
    cli_rtt_ms: float | None = None
    flow_id: str = ''
    cli_reply: str = ''


def build_slots(imsis: list[str], t0_mono: float, t0_wall: float, stagger_s: float,
                interval_s: float, duration_s: float) -> list[Slot]:
    """UE i: initial at T0 + i*stagger, then every interval; only slots
    planned strictly before T0 + duration are scheduled."""
    slots = []
    for i, ue in enumerate(imsis):
        k = 0
        while True:
            off = i * stagger_s + k * interval_s
            if off >= duration_s:
                break
            slots.append(Slot(ue, i, k, t0_mono + off, t0_wall + off))
            k += 1
    slots.sort(key=lambda s: (s.planned_mono, s.ue_index))
    return slots


# ---------------------------------------------------------------- flows
@dataclass
class Flow:
    flow_id: str
    ue: str
    kind: str                     # initial | rereg
    slot_k: int
    planned_wall: float
    trigger_wall: float | None = None     # rereg: CLI send time; initial: power-on
    dereg_start: float | None = None
    dereg_ok: float | None = None
    gate_wait: float | None = None
    gate_release: float | None = None
    attempts: list = field(default_factory=list)    # [(t, cause)]
    accept: float | None = None
    accept_ignored: int = 0
    reg_ok: float | None = None
    pdu_ok: float | None = None
    tun_ip: str = ''
    timers: list = field(default_factory=list)      # [(t, code, class)]
    errors: list = field(default_factory=list)      # [(t, msg)]
    result: str = 'in_progress'
    result_detail: str = ''
    late_events: list = field(default_factory=list)

    @property
    def first_req(self):
        return self.attempts[0][0] if self.attempts else None

    @property
    def latency_ms(self):
        if self.accept is None or self.first_req is None:
            return None
        return round((self.accept - self.first_req) * 1000.0, 3)

    @property
    def done(self):
        return self.result != 'in_progress'


class UeTracker:
    """Per-UE event pairing.  Events are attached to the UE's current flow;
    after a flow is closed (success/timeout/failure) further events go to
    `late_events` until the next flow opens."""

    def __init__(self, ue: str, timeouts: dict):
        self.ue = ue
        self.to = timeouts
        self.flows: list[Flow] = []
        self.cur: Flow | None = None
        self.ready = False          # registered + PDU, may receive a trigger
        self.pending_cause = ''
        self.blocked_reason = ''
        self.power_on = None        # first PLMN-SEARCH state (UE-log time)
        self.limited_service = None

    # -- flow opening (called by runner) ---------------------------------
    def open_flow(self, kind: str, slot_k: int, planned_wall: float,
                  trigger_wall: float) -> Flow:
        f = Flow(f'{self.ue}#{len(self.flows):04d}', self.ue, kind, slot_k,
                 planned_wall, trigger_wall)
        self.flows.append(f)
        self.cur = f
        self.ready = False
        return f

    def _close(self, f: Flow, result: str, detail: str = ''):
        if not f.done:
            f.result, f.result_detail = result, detail

    # -- events ------------------------------------------------------------
    def feed(self, ev: Event):
        f = self.cur
        if ev.kind == 'POWER_ON' and self.power_on is None:
            self.power_on = ev.t
        if ev.kind == 'LIMITED' and self.limited_service is None:
            self.limited_service = ev.t
        if ev.kind in ('POWER_ON', 'LIMITED'):
            return
        if ev.kind == 'PDU_OK':
            self.ready = True
            self.blocked_reason = ''
        if ev.kind in ('RLF', 'NO_CELL', 'RRC_FAIL', 'GATE_TIMEOUT', 'SWITCH_OFF'):
            self.ready = False
        if f is None:
            return
        if f.done:
            if ev.kind == 'TUN_UP' and f.result == 'success' and not f.tun_ip:
                f.tun_ip = ev.data.get('ip', '')   # TUN line follows PDU success
                return
            f.late_events.append((ev.t, ev.kind, ev.msg))
            return
        k = ev.kind
        if k == 'DEREG_START' and f.dereg_start is None:
            f.dereg_start = ev.t
        elif k == 'DEREG_OK' and f.dereg_ok is None:
            f.dereg_ok = ev.t
        elif k == 'GATE_WAIT':
            f.gate_wait = ev.t
        elif k == 'GATE_RELEASE':
            f.gate_release = ev.t
        elif k == 'GATE_TIMEOUT':
            self._close(f, 'failed', 'gate_timeout')
            self.blocked_reason = 'gate_timeout'
        elif k == 'REQ_CAUSE':
            self.pending_cause = ev.data.get('cause', '')
        elif k == 'REQ':
            f.attempts.append((ev.t, self.pending_cause))
            self.pending_cause = ''
        elif k == 'ACCEPT' and f.accept is None and f.attempts:
            f.accept = ev.t
        elif k == 'ACCEPT_IGNORED':
            f.accept_ignored += 1
        elif k == 'REG_OK' and f.attempts:
            f.reg_ok = ev.t
            if f.accept is None:      # defensive: should not happen
                f.accept = ev.t
        elif k == 'REG_FAIL':
            f.errors.append((ev.t, ev.msg))
            # UERANSIM may retry (abnormal case); stay open until timeout
        elif k == 'TIMER':
            code = int(ev.data['code'])
            f.timers.append((ev.t, code, timer_class(code)))
        elif k == 'PDU_OK' and f.reg_ok is not None:
            f.pdu_ok = ev.t
            self._close(f, 'success')
        elif k == 'PDU_REJECT':
            f.errors.append((ev.t, ev.msg))
        elif k == 'TUN_UP':
            f.tun_ip = ev.data.get('ip', '')
        elif k in ('RLF', 'RRC_FAIL', 'NO_CELL', 'ERROR'):
            f.errors.append((ev.t, ev.msg))

    # -- deadlines (wall clock) ------------------------------------------
    def check_deadlines(self, now_wall: float):
        f = self.cur
        if f is None or f.done:
            return
        to = self.to
        if f.kind == 'rereg' and f.dereg_ok is None:
            if now_wall - f.trigger_wall > to['dereg_s']:
                self._close(f, 'timeout', 'dereg_timeout')
            return
        if not f.attempts:
            start = f.dereg_ok if f.kind == 'rereg' else f.trigger_wall
            limit = to['initial_request_s'] if f.kind == 'initial' else to['dereg_s']
            if now_wall - start > limit:
                self._close(f, 'timeout', 'no_registration_request')
            return
        if f.reg_ok is None:
            if now_wall - f.first_req > to['registration_s']:
                self._close(f, 'timeout', 'registration_timeout')
            return
        if f.pdu_ok is None and now_wall - f.reg_ok > to['pdu_s']:
            self._close(f, 'timeout', 'pdu_timeout')

    def close_for_drain(self, reason: str):
        if self.cur is not None and not self.cur.done:
            self._close(self.cur, 'incomplete', reason)


# ---------------------------------------------------------------- summary
def pct(sorted_vals, p):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return sorted_vals[int(k)]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def stats(vals):
    v = sorted(x for x in vals if x is not None)
    if not v:
        return {'n': 0}
    return {'n': len(v), 'min': v[0], 'p50': pct(v, 50), 'p90': pct(v, 90),
            'p95': pct(v, 95), 'p99': pct(v, 99), 'max': v[-1],
            'mean': sum(v) / len(v)}


def in_window(f: Flow, t0_wall: float, duration: float) -> bool:
    """First Request in [T0, T0+duration).  A flow that never sent a Request
    (e.g. UE stuck in LIMITED-SERVICE, dereg timeout) is counted by its
    planned time so it stays visible in the window denominators."""
    t = f.first_req if f.first_req is not None else f.planned_wall
    return t0_wall <= t < t0_wall + duration


def startup_loop_end(trackers: dict, stagger_s: float):
    """UERANSIM -t start loop holds the UE-map lock until after the last
    UE start + one stagger sleep; CLI commands wait during that time."""
    t = [tr.power_on for tr in trackers.values() if tr.power_on is not None]
    return (max(t) + stagger_s) if t else None


def summarize(slots: list[Slot], flows: list[Flow], t0_wall: float, duration: float,
              trackers: dict | None = None, stagger_s: float = 0.0,
              gate_p99_ms: float = 50.0) -> dict:
    sched = {'planned_total': len(slots),
             'executed': sum(s.status == 'executed' for s in slots),
             'skipped': {}}
    for s in slots:
        if s.status != 'executed':
            key = s.reason or s.status
            sched['skipped'][key] = sched['skipped'].get(key, 0) + 1
    late = [((s.actual_mono - s.planned_mono) * 1000.0) for s in slots
            if s.status == 'executed' and s.k > 0 and s.actual_mono is not None]
    sched['trigger_lateness_ms'] = stats(late)
    sched['cli_rtt_ms'] = stats([s.cli_rtt_ms for s in slots if s.cli_rtt_ms is not None])
    byid = {f.flow_id: f for f in flows}
    ue_dev = []
    for s in slots:
        f = byid.get(s.flow_id)
        if s.k > 0 and f is not None and f.dereg_start is not None:
            ue_dev.append((f.dereg_start - s.planned_wall) * 1000.0)
    sched['ue_dereg_start_minus_planned_ms'] = stats(ue_dev)
    loop_end = startup_loop_end(trackers, stagger_s) if trackers else None
    dev_after = []
    n_startup = 0
    for s in slots:
        f = byid.get(s.flow_id)
        if s.k > 0 and f is not None and f.dereg_start is not None:
            if loop_end is not None and s.planned_wall < loop_end:
                n_startup += 1
            else:
                dev_after.append((f.dereg_start - s.planned_wall) * 1000.0)
    sched['startup_loop_end_utc_epoch'] = loop_end
    sched['triggers_planned_during_startup_loop'] = n_startup
    sched['ue_dereg_start_minus_planned_ms_excluding_startup_loop'] = stats(dev_after)
    p99 = sched['ue_dereg_start_minus_planned_ms'].get('p99')
    gate = {'metric': 'ue_dereg_start_minus_planned_ms p99 over ALL executed triggers',
            'threshold_p99_ms': gate_p99_ms, 'observed_p99_ms': p99,
            'pass': None if p99 is None else p99 < gate_p99_ms,
            'n_triggers': sched['ue_dereg_start_minus_planned_ms'].get('n', 0),
            'info_send_lateness_p99_ms': sched['trigger_lateness_ms'].get('p99'),
            'info_excluding_startup_loop_p99_ms':
                sched['ue_dereg_start_minus_planned_ms_excluding_startup_loop'].get('p99'),
            'policy': ('decided 2026-11-18: threshold 50 ms fixed; a failing gate is recorded '
                       'as-is and flagged (schedule_gate_failed); the run stays valid and is not '
                       'excluded or rerun because of it')}
    sched['ue_dereg_start_note'] = ('UE-log time (ms res.) of Starting de-registration minus '
                                    'planned trigger time; includes ~20 ms UE CLI processing.')

    win = [f for f in flows if in_window(f, t0_wall, duration)]
    out_of_window = [f for f in flows if not in_window(f, t0_wall, duration)]

    def block(fs):
        res = {}
        for f in fs:
            key = f.result if not f.result_detail else f'{f.result}:{f.result_detail}'
            res[key] = res.get(key, 0) + 1
        ok_lat = [f.latency_ms for f in fs if f.accept is not None]
        return {
            'flows': len(fs),
            'results': res,
            'accepted': sum(f.accept is not None for f in fs),
            'no_accept': sum(f.accept is None for f in fs),
            'no_request': sum(f.first_req is None for f in fs),
            'with_retry': sum(len(f.attempts) > 1 for f in fs),
            'attempts_total': sum(len(f.attempts) for f in fs),
            'accept_ignored_total': sum(f.accept_ignored for f in fs),
            'latency_ms_accepted_only': stats(ok_lat),
        }

    load = None
    if trackers:
        never = sorted(u for u, tr in trackers.items()
                       if not any(f.accept is not None for f in tr.flows))
        limited = sorted(u for u, tr in trackers.items() if tr.limited_service is not None)
        load = {'ues_configured': len(trackers),
                'ues_with_any_accept': len(trackers) - len(never),
                'ues_never_registered': never,
                'ues_entered_limited_service': limited,
                'load_deviation': bool(never),
                'policy': 'recorded and kept (decision 2026-11-18): run stays valid but is '
                          'flagged; effective load = ues_with_any_accept'}
    flags = []
    if gate['pass'] is False:
        flags.append('schedule_gate_failed')
    if load and load['load_deviation']:
        flags.append('load_deviation')
    return {
        'flags': flags,
        'schedule_gate': gate,
        'load': load,
        'denominators_note': (
            'schedule.planned_total = all planned slots (initial + triggers) with planned '
            'time < T0+duration; window flows = flows whose FIRST Registration Request is in '
            '[T0, T0+duration). Latency stats include only flows that received an Accept; '
            'flows without Accept are counted in results/no_accept, never as 0 ms.'),
        'schedule': sched,
        'window_all': block(win),
        'window_initial': block([f for f in win if f.kind == 'initial']),
        'window_rereg': block([f for f in win if f.kind == 'rereg']),
        'outside_window_flows': {
            'count': len(out_of_window),
            'request_after_window': sum(f.first_req is not None for f in out_of_window),
            'no_request_planned_outside': sum(f.first_req is None for f in out_of_window),
        },
    }


FLOW_FIELDS = ['flow_id', 'ue', 'kind', 'slot_k', 'planned_utc', 'trigger_utc',
               'dereg_start_utc', 'dereg_ok_utc', 'gate_wait', 'gate_release',
               'first_request_utc', 'accept_utc', 'reg_ok_utc', 'pdu_ok_utc',
               'latency_ms', 'attempts', 'accept_ignored', 'timers', 'result',
               'result_detail', 'tun_ip', 'in_window', 'errors', 'late_events']


def flow_row(f: Flow, t0_wall: float, duration: float, iso) -> dict:
    o = lambda t: iso(t) if t is not None else ''
    return {
        'flow_id': f.flow_id, 'ue': f.ue, 'kind': f.kind, 'slot_k': f.slot_k,
        'planned_utc': o(f.planned_wall), 'trigger_utc': o(f.trigger_wall),
        'dereg_start_utc': o(f.dereg_start), 'dereg_ok_utc': o(f.dereg_ok),
        'gate_wait': int(f.gate_wait is not None),
        'gate_release': int(f.gate_release is not None),
        'first_request_utc': o(f.first_req), 'accept_utc': o(f.accept),
        'reg_ok_utc': o(f.reg_ok), 'pdu_ok_utc': o(f.pdu_ok),
        'latency_ms': '' if f.latency_ms is None else f.latency_ms,
        'attempts': len(f.attempts), 'accept_ignored': f.accept_ignored,
        'timers': ';'.join(f'T{c}:{cl}' for _, c, cl in f.timers),
        'result': f.result, 'result_detail': f.result_detail, 'tun_ip': f.tun_ip,
        'in_window': int(in_window(f, t0_wall, duration)),
        'errors': ' | '.join(m for _, m in f.errors)[:500],
        'late_events': ' | '.join(k for _, k, _ in f.late_events)[:300],
    }
