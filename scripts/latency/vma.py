"""VM B client for the VM A restricted gate (docs/VMA-GATE-INTERFACE.md v1;
gate >= 1.2 adds the qkd / pqc-qkd profiles, docs/VMA-GATE-1.2.md).

Only the four verbs of the interface are ever sent.  Every argument is
validated locally with the same patterns the gate uses, every call (request,
exit code, raw stdout, parsed JSON, UTC times) is appended to a JSONL log, and
responses are checked against what the experiment requires.  Nothing here
retries automatically.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from .runtime import utc_iso

GATE_VERSION = '1'
PROFILES = ('classical', 'pqc', 'qkd', 'pqc-qkd')
QKD_PROFILES = ('qkd', 'pqc-qkd')
PROFILE_RE = re.compile(r'^(classical|pqc|qkd|pqc-qkd)$')
RUN_ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{5,80}$')
UTC_RE = re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$')
INT_RE = re.compile(r'^\d{1,7}$')
# gate >= 1.2 read-only log verb: one SBI NF, UPF, a QKDN container or the gate's own log
LOG_SOURCE_RE = re.compile(r'^(nrf|amf|smf|ausf|udm|udr|pcf|nssf|bsf|upf|'
                           r'qkdn-manager|qkdn-node-[a-i]|gate)$')
LOG_MAX_WINDOW_S = 3600
VERBS = {
    'status': [],
    'prepare': [PROFILE_RE, RUN_ID_RE],
    'post-check': [RUN_ID_RE, UTC_RE, UTC_RE, INT_RE],
    'abort': [RUN_ID_RE],
    'logs': [LOG_SOURCE_RE, UTC_RE, UTC_RE],
}
TIMEOUTS = {'status': 30, 'prepare': 1320, 'post-check': 300, 'abort': 120, 'logs': 60}
# prepare 1320 s: gate 1.3 waits up to 900 s for the QKDN pool (root deadline 1200 s,
# SSH launcher 1260 s).  gate >= 1.3 (docs/VMA-GATE-1.2.md section 10): CPU isolation and QKDN readiness
CORE_CONTAINERS = ('db', 'nrf', 'amf', 'smf', 'ausf', 'udm', 'udr', 'pcf', 'nssf', 'bsf', 'upf')
QKDN_CONTAINERS = ('qkdn-manager',) + tuple(f'qkdn-node-{c}' for c in 'abcdefghi')
QKDN_NODES = 9
KME_SLOW_MS = 3000          # NF qkdn-client CURLOPT_TIMEOUT_MS
EXIT_MEANING = {0: 'ok', 1: 'step failed', 2: 'bad argument / not allowed', 3: 'busy'}


# Expected TLS evidence per profile (normalised: lower-case, alphanumerics only,
# so OpenSSL's "x25519" and "X25519" compare equal).  cipher/psk/kex are
# reported from gate 1.2 on and are required there; QKD profiles need 1.2.
CIPHER = 'tlsaes256gcmsha384'
TLS_EXPECT = {
    'classical': {'protocol': 'tlsv13', 'group': lambda g: g == 'x25519',
                  'signature': lambda x: 'rsapss' in x, 'verification': 'ok',
                  'psk': 'no', 'kex': 'dhe',
                  'text': 'TLSv1.3, group X25519, RSA-PSS signature'},
    'pqc': {'protocol': 'tlsv13', 'group': lambda g: g == 'x25519mlkem768',
            'signature': lambda x: 'mldsa65' in x, 'verification': 'ok',
            'psk': 'no', 'kex': 'dhe',
            'text': 'TLSv1.3, group X25519MLKEM768, ML-DSA-65 signature'},
    'qkd': {'protocol': 'tlsv13', 'group': lambda g: g == 'none',
            'signature': lambda x: x == 'none', 'verification': 'psk',
            'psk': 'yes', 'kex': 'pskke',
            'text': 'TLSv1.3, QKDN PSK only (psk_ke, group none, no certificate)'},
    'pqc-qkd': {'protocol': 'tlsv13', 'group': lambda g: g == 'x25519mlkem768',
                'signature': lambda x: x == 'none', 'verification': 'psk',
                'psk': 'yes', 'kex': 'pskdheke',
                'text': 'TLSv1.3, QKDN PSK + X25519MLKEM768 (psk_dhe_ke, no certificate)'},
}
# normalised KEX label of each profile, as used in post-check tls_handshakes.by_kex
KEX_OF = {'classical': 'dhe', 'pqc': 'dhe', 'qkd': 'psk_ke', 'pqc-qkd': 'psk_dhe_ke'}


def _norm(v) -> str:
    return re.sub(r'[^a-z0-9]', '', str(v or '').lower())


def tls_evidence_problems(profile: str, ev: dict, v12: bool = False) -> list[str]:
    exp = TLS_EXPECT[profile]
    probs = []
    if not isinstance(ev, dict):
        return [f'tls_evidence missing for {profile} (expected {exp["text"]})']
    if _norm(ev.get('protocol')) != exp['protocol']:
        probs.append(f'tls protocol {ev.get("protocol")!r}')
    if not exp['group'](_norm(ev.get('group'))):
        probs.append(f'tls group {ev.get("group")!r} does not match {profile}')
    if not exp['signature'](_norm(ev.get('signature'))):
        probs.append(f'tls signature {ev.get("signature")!r} does not match {profile}')
    if _norm(ev.get('verification')) != exp['verification']:
        probs.append(f'tls verification {ev.get("verification")!r}')
    if v12 or profile in QKD_PROFILES:
        if _norm(ev.get('cipher')) != CIPHER:
            probs.append(f'tls cipher {ev.get("cipher")!r} is not TLS_AES_256_GCM_SHA384')
        if _norm(ev.get('psk')) != exp['psk']:
            probs.append(f'tls psk {ev.get("psk")!r} does not match {profile}')
        if _norm(ev.get('kex')) != exp['kex']:
            probs.append(f'tls kex {ev.get("kex")!r} does not match {profile}')
    if probs:
        probs.append(f'expected {exp["text"]}')
    return probs


def gate_minor(status: dict) -> tuple[int, int]:
    try:
        parts = [int(x) for x in str(status.get('gate_version', '')).split('.')[:2]]
    except ValueError:
        return (0, 0)
    return (parts + [0, 0])[0], (parts + [0, 0])[1]


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def post_check_flags(status: dict, post: dict, profile: str | None = None) -> list[str]:
    """Record-and-flag (never stop): SBI capture fields of gate >= 1.1, TLS/QKD
    accounting of gate >= 1.2 and VM A warnings.  A flagged run is kept and
    reported as such; the analysis decides whether it is excluded (a run with
    qkd_fallback is never pooled with clean QKD runs)."""
    flags = []
    if gate_minor(status) >= (1, 1):
        if not post.get('sbi_bytes_file') or not post.get('sbi_pcap_file'):
            flags.append('sbi_files_missing')
        d = post.get('capture_drops')
        if not isinstance(d, int) or isinstance(d, bool):
            flags.append('sbi_capture_drops_unknown')
        elif d > 0:
            flags.append('sbi_capture_drops')
    if gate_minor(status) >= (1, 2) and profile:
        flags += _tls_qkd_flags(profile, post)
    if gate_minor(status) >= (1, 3) and profile:
        flags += _gate13_flags(profile, post)
    if post.get('warnings'):
        flags.append('vma_post_check_warnings')
    return flags


def _tls_qkd_flags(profile: str, post: dict) -> list[str]:
    flags = []
    hs = post.get('tls_handshakes')
    if not isinstance(hs, dict) or not isinstance(hs.get('by_kex'), dict):
        return ['tls_handshakes_missing']
    by_kex = {k: _count(v) for k, v in hs['by_kex'].items()}
    want = KEX_OF[profile]
    if any(v is None for v in by_kex.values()):
        flags.append('tls_handshakes_missing')
    if any(k != want and v for k, v in by_kex.items()):
        flags.append('tls_kex_mismatch')
    if _count(hs.get('other_cipher')) != 0:
        flags.append('tls_cipher_mismatch' if _count(hs.get('other_cipher')) else 'tls_handshakes_missing')
    if _count(hs.get('failed')):
        flags.append('tls_handshake_failures')
    psk_yes, psk_no = _count(hs.get('psk_yes')), _count(hs.get('psk_no'))
    q = post.get('qkd')
    if profile not in QKD_PROFILES:
        if psk_yes:
            flags.append('unexpected_psk')
        return flags
    if psk_no:
        flags.append('qkd_fallback')            # a non-PSK handshake in a QKD run
    if not isinstance(q, dict):
        return flags + ['qkd_evidence_missing']
    if _count(q.get('fallback_handshakes')):
        flags.append('qkd_fallback')
    if _count(q.get('key_request_failures')) or _count(q.get('no_prefetched_key')) \
            or _count(q.get('certificate_refused')):
        flags.append('qkd_key_failures')
    consumed = _count(q.get('keys_consumed'))
    if consumed is None:
        flags.append('qkd_evidence_missing')
    elif consumed != (by_kex.get(want) or 0):
        flags.append('qkd_key_count_mismatch')  # every new PSK connection consumes one key
    if not post.get('qkdn_resources_file') or not post.get('km_traffic_file'):
        flags.append('qkdn_files_missing')
    return sorted(set(flags), key=flags.index)


def _gate13_flags(profile: str, post: dict) -> list[str]:
    """Gate >= 1.3 window evidence (record and flag, never stop)."""
    flags = []
    rp = post.get('resource_policy')
    if not isinstance(rp, dict) or rp.get('cpuset_changed') is not False:
        flags.append('cpuset_unverified' if not isinstance(rp, dict)
                     or rp.get('cpuset_changed') is None else 'cpuset_changed')
    h = post.get('qkdn_health')
    bad = _count(h.get('not_online_samples')) if isinstance(h, dict) else None
    if bad is None:
        flags.append('qkdn_health_missing')
    elif bad:
        flags.append('qkdn_degraded')
    sbi = post.get('sbi_events')
    if not isinstance(sbi, dict) or any(_count(sbi.get(k)) is None for k in
                                        ('slow_responses', 'buffered_input_releases',
                                         'connection_timer_expired', 'smf_unhandled_sbi_events')):
        flags.append('sbi_events_missing')
    else:
        if sbi['slow_responses']:
            flags.append('sbi_slow_responses')
        if sbi['connection_timer_expired']:
            flags.append('sbi_timeouts')
        if sbi['smf_unhandled_sbi_events']:
            flags.append('smf_stuck_context')
    if profile in QKD_PROFILES:
        lat = ((post.get('qkd') or {}).get('kme_latency_ms') or {})
        mx = lat.get('max') if isinstance(lat, dict) else None
        if not isinstance(mx, (int, float)) or isinstance(mx, bool):
            flags.append('kme_latency_missing')
        elif mx >= KME_SLOW_MS:
            flags.append('kme_slow')
    return flags


def resource_policy_problems(profile: str, j: dict, policy: dict) -> list[str]:
    """Prepare answer of gate >= 1.3 against the plan's resource policy:
    every core container on policy core_cpuset, every QKDN container on
    qkdn_cpuset and running for ALL profiles (same background load), and for
    QKD profiles the KME pools ready (9 nodes online, min link >= threshold)."""
    probs = []
    rp = j.get('resource_policy')
    if not isinstance(rp, dict) or not isinstance(rp.get('containers'), dict):
        return [f'resource_policy missing: {rp}']
    cs = rp['containers']
    for name in CORE_CONTAINERS:
        if cs.get(name) != policy['core_cpuset']:
            probs.append(f'cpuset {name}={cs.get(name)!r} != {policy["core_cpuset"]}')
    for name in QKDN_CONTAINERS:
        if cs.get(name) != policy['qkdn_cpuset']:
            probs.append(f'cpuset {name}={cs.get(name)!r} != {policy["qkdn_cpuset"]}')
    q = j.get('qkdn') or {}
    if q.get('running') is not True:
        probs.append(f'qkdn must run for every profile: running={q.get("running")!r}')
    if profile in QKD_PROFILES:
        r = q.get('ready') if isinstance(q.get('ready'), dict) else {}
        online, low = _count(r.get('nodes_online')), _count(r.get('min_link_available_bits'))
        thr = _count(r.get('threshold_bits'))
        if online != QKDN_NODES:
            probs.append(f'qkdn nodes_online {online!r} != {QKDN_NODES}')
        if low is None or thr is None or thr < policy['qkdn_min_link_bits'] or low < thr:
            probs.append(f'qkdn pool not ready: {r}')
    return probs


class GateError(Exception):
    """Gate call failed or its answer does not allow the experiment to go on."""


def _parse_utc(s: str):
    import datetime as _dt
    return _dt.datetime.fromisoformat(s.replace('Z', '+00:00'))


def to_gate_utc(iso: str) -> str:
    """'2026-11-18T13:25:37.025489+00:00' -> '2026-11-18T13:25:37.025489Z'."""
    s = iso.replace('+00:00', 'Z')
    if not UTC_RE.match(s):
        raise ValueError(f'not a UTC ISO time: {iso}')
    return s


class VmaGate:
    def __init__(self, host: str, user: str, key: str, known_hosts: str,
                 log_path: Path | None = None, ssh_cmd: list[str] | None = None):
        self.host, self.user, self.key, self.known_hosts = host, user, key, known_hosts
        self.log_path = log_path
        # ssh_cmd override is for tests (fake gate); production uses real ssh
        self.ssh_cmd = ssh_cmd

    def _argv(self, remote: str) -> list[str]:
        if self.ssh_cmd is not None:
            return [*self.ssh_cmd, remote]
        return ['ssh', '-i', self.key, '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
                '-o', 'StrictHostKeyChecking=yes', '-o', f'UserKnownHostsFile={self.known_hosts}',
                '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15',
                '-T', f'{self.user}@{self.host}', remote]

    def raw(self, remote: str, timeout: float = 30):
        """Send an arbitrary string (used ONLY by the acceptance self-test to
        prove that non-interface commands are refused)."""
        t0 = time.time()
        try:
            p = subprocess.run(self._argv(remote), capture_output=True, text=True,
                               timeout=timeout)
            rc, out, err = p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            rc, out, err = None, '', f'timeout after {timeout}s'
        rec = {'request': remote, 'sent_utc': utc_iso(t0), 'done_utc': utc_iso(time.time()),
               'exit': rc, 'stdout': out[-20000:], 'stderr': err[-4000:]}
        try:
            rec['json'] = json.loads(out) if out.strip() else None
        except json.JSONDecodeError:
            rec['json'] = None
        if self.log_path:
            with open(self.log_path, 'a') as f:
                f.write(json.dumps(rec) + '\n')
        return rec

    def call(self, verb: str, *args: str) -> dict:
        if verb not in VERBS:
            raise ValueError(f'verb not in interface: {verb}')
        pats = VERBS[verb]
        if len(args) != len(pats):
            raise ValueError(f'{verb}: expected {len(pats)} args, got {len(args)}')
        for a, rx in zip(args, pats):
            if not rx.match(a):
                raise ValueError(f'{verb}: invalid argument {a!r}')
        rec = self.raw(' '.join([verb, *args]), TIMEOUTS[verb])
        if rec['exit'] is None:
            raise GateError(f'{verb}: {rec["stderr"]}')
        j = rec['json']
        if not isinstance(j, dict):
            raise GateError(f'{verb}: exit {rec["exit"]} ({EXIT_MEANING.get(rec["exit"], "?")}), '
                            f'no JSON on stdout; stderr: {rec["stderr"][-300:]}')
        if rec['exit'] != 0 or j.get('ok') is not True:
            raise GateError(f'{verb}: exit {rec["exit"]} ({EXIT_MEANING.get(rec["exit"], "?")}) '
                            f'error={j.get("error")!r}')
        if j.get('verb') not in (None, verb):
            raise GateError(f'{verb}: answer is for verb {j.get("verb")!r}')
        return j

    # ---------------------------------------------------------- checked steps
    def status(self) -> dict:
        j = self.call('status')
        # interface major version must match ("1", "1.0.0", "1.2" ... are v1)
        if str(j.get('gate_version', '')).split('.')[0] != GATE_VERSION:
            raise GateError(f'gate_version {j.get("gate_version")!r} is not major {GATE_VERSION}')
        if j.get('busy') or j.get('maintenance'):
            raise GateError(f'VM A busy={j.get("busy")} maintenance={j.get("maintenance")}')
        return j

    def prepare(self, profile: str, run_id: str, expect_subscribers: int,
                gate_v12: bool = False, conn_max_age_s: int | None = None,
                resource_policy: dict | None = None, gate_v13: bool = False) -> dict:
        """gate_v12: the gate reported version >= 1.2 (cipher/psk/kex and
        conn_policy are then required).  conn_max_age_s: the plan's value,
        which VM A's conn_policy must equal (None = plan does not fix it).
        resource_policy: the plan's CPU isolation / QKDN policy; needs gate
        >= 1.3 and is checked with resource_policy_problems()."""
        if profile in QKD_PROFILES and not gate_v12:
            raise GateError(f'profile {profile} needs gate >= 1.2')
        if resource_policy is not None and not gate_v13:
            raise GateError('a plan with resource_policy needs gate >= 1.3')
        if conn_max_age_s is not None and not gate_v12:
            raise GateError('a plan with conn_max_age_s needs gate >= 1.2')
        j = self.call('prepare', profile, run_id)
        problems = []
        if j.get('run_id') != run_id:
            problems.append(f'run_id {j.get("run_id")!r}')
        if j.get('profile') != profile:
            problems.append(f'profile {j.get("profile")!r} != {profile}')
        if j.get('profile_verified') is not True:
            problems.append('profile_verified is not true')
        if not j.get('ready_utc'):
            problems.append('ready_utc missing')
        b = j.get('baseline') or {}
        if b.get('amf_registered_ues') != 0 or b.get('smf_sessions') != 0:
            problems.append(f'baseline not zero: {b}')
        problems += tls_evidence_problems(profile, j.get('tls_evidence'), gate_v12)
        if gate_v12:
            cp = j.get('conn_policy') or {}
            age = _count(cp.get('max_age_s'))
            if age is None:
                problems.append(f'conn_policy.max_age_s missing: {cp}')
            elif conn_max_age_s is not None and age != conn_max_age_s:
                problems.append(f'conn_policy.max_age_s {age} != plan {conn_max_age_s}')
            if cp.get('fresh_per_request') is not False:
                problems.append(f'conn_policy.fresh_per_request must be false: {cp}')
            if profile in QKD_PROFILES and (j.get('qkdn') or {}).get('healthy') is not True:
                problems.append(f'qkdn not healthy: {j.get("qkdn")}')
        if resource_policy is not None:
            problems += resource_policy_problems(profile, j, resource_policy)
        sub = j.get('subscribers') or {}
        if not isinstance(sub.get('count'), int) or sub['count'] < expect_subscribers:
            problems.append(f'subscribers {sub} < {expect_subscribers}')
        if problems:
            raise GateError('prepare not acceptable: ' + '; '.join(problems))
        return j

    def post_check(self, run_id: str, t0_utc: str, end_utc: str, expected_sessions: int) -> dict:
        j = self.call('post-check', run_id, to_gate_utc(t0_utc), to_gate_utc(end_utc),
                      str(expected_sessions))
        problems = []
        if j.get('run_id') != run_id:
            problems.append(f'run_id {j.get("run_id")!r}')
        s = j.get('sessions') or {}
        pr = s.get('paired')
        # v1 accepts paired:true, or paired as a count that equals established == released ==
        # expected with both unmatched lists empty (VM A gate 1.0.0 reports the count)
        paired_ok = pr is True or (
            isinstance(pr, int) and not isinstance(pr, bool)
            and pr == s.get('established') == s.get('released') == s.get('expected') == expected_sessions
            and s.get('unmatched_established', []) == [] and s.get('unmatched_released', []) == [])
        if not paired_ok:
            problems.append(f'sessions not paired: {s}')
        if s.get('match') is not True:
            problems.append(f'session count mismatch: {s}')
        c = j.get('counters_after') or {}
        if c.get('zero') is not True:
            problems.append(f'counters not zero: {c}')
        if problems:
            raise GateError('post-check not acceptable: ' + '; '.join(problems))
        return j

    def abort(self, run_id: str) -> dict:
        return self.call('abort', run_id)

    def logs(self, source: str, since_utc: str, until_utc: str) -> dict:
        """Read-only (gate >= 1.2): log lines of one container in [since, until)."""
        since, until = to_gate_utc(since_utc), to_gate_utc(until_utc)
        span = (_parse_utc(until) - _parse_utc(since)).total_seconds()
        if not 0 < span <= LOG_MAX_WINDOW_S:
            raise ValueError(f'logs window must be 0 < span <= {LOG_MAX_WINDOW_S} s, got {span}')
        j = self.call('logs', source, since, until)
        if j.get('source') != source or not isinstance(j.get('lines'), list):
            raise GateError(f'logs: unexpected answer source={j.get("source")!r}')
        return j
