#!/usr/bin/env python3
"""Fake VM A gate for tests: same argument rules and JSON shapes as
docs/VMA-GATE-INTERFACE.md.  argv[1] plays the role of $SSH_ORIGINAL_COMMAND.
FAKE_GATE_MODE: ok | unverified | mismatch | busy | prepfail | wrongtls | fallback | wrongkex.
FAKE_GATE_VERSION >= 1.2 adds the gate 1.2 fields (docs/VMA-GATE-1.2.md);
FAKE_GATE_MAX_AGE sets conn_policy.max_age_s (default 0)."""
import json
import os
import re
import sys

P = {'profile': r'^(classical|pqc|qkd|pqc-qkd)$', 'run_id': r'^[a-z0-9][a-z0-9-]{5,80}$',
     'utc': r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$', 'int': r'^\d{1,7}$',
     'source': r'^(nrf|amf|smf|ausf|udm|udr|pcf|nssf|bsf|upf|qkdn-manager|qkdn-node-[a-i]|gate)$'}
SPEC = {'status': [], 'prepare': ['profile', 'run_id'],
        'post-check': ['run_id', 'utc', 'utc', 'int'], 'abort': ['run_id'],
        'logs': ['source', 'utc', 'utc']}
mode = os.environ.get('FAKE_GATE_MODE', 'ok')
ver = os.environ.get('FAKE_GATE_VERSION', '1')
v12 = tuple(int(x) for x in (ver.split('.') + ['0', '0'])[:2]) >= (1, 2)
v13 = tuple(int(x) for x in (ver.split('.') + ['0', '0'])[:2]) >= (1, 3)
CORE = 'db nrf amf smf ausf udm udr pcf nssf bsf upf'.split()
QKDN = ['qkdn-manager'] + [f'qkdn-node-{c}' for c in 'abcdefghi']


def v13_prepare(prof):
    cs = {n: os.environ.get('FAKE_GATE_CORE_CPUSET', '0-2') for n in CORE}
    cs.update({n: '3-5' for n in QKDN})
    if mode == 'cpusetwrong':
        cs['amf'] = '0-5'
    low = 1000 if mode == 'poolnotready' else 27904
    return {'resource_policy': {'containers': cs},
            'qkdn': {'running': True, 'healthy': True, 'kme_pool': {'a': 1000},
                     'ready': ({'nodes_online': 9, 'min_link_available_bits': low,
                                'threshold_bits': 16384, 'waited_s': 3}
                               if prof in ('qkd', 'pqc-qkd') else None)}}


def v13_post(prof):
    return {'resource_policy': {'containers': {}, 'cpuset_changed': False},
            'qkdn_health': {'samples': 5, 'not_online_samples': 0},
            'sbi_events': {'slow_responses': 2 if mode == 'kmeslow' else 0,
                           'buffered_input_releases': 0, 'connection_timer_expired': 0,
                           'smf_unhandled_sbi_events': 0},
            'kme_latency_ms': {'max': 3200.0 if mode == 'kmeslow' else 900.0, 'p50': 100.0,
                               'p99': 800.0, 'n': 40}}
TLS = {'classical': {'protocol': 'TLSv1.3', 'group': 'x25519', 'signature': 'rsa_pss_rsae_sha256',
                     'verification': 'OK', 'cipher': 'TLS_AES_256_GCM_SHA384', 'psk': 'no', 'kex': 'dhe'},
       'pqc': {'protocol': 'TLSv1.3', 'group': 'X25519MLKEM768', 'signature': 'mldsa65',
               'verification': 'OK', 'cipher': 'TLS_AES_256_GCM_SHA384', 'psk': 'no', 'kex': 'dhe'},
       'qkd': {'protocol': 'TLSv1.3', 'group': 'none', 'signature': 'none', 'verification': 'psk',
               'cipher': 'TLS_AES_256_GCM_SHA384', 'psk': 'yes', 'kex': 'psk_ke'},
       'pqc-qkd': {'protocol': 'TLSv1.3', 'group': 'X25519MLKEM768', 'signature': 'none',
                   'verification': 'psk', 'cipher': 'TLS_AES_256_GCM_SHA384', 'psk': 'yes',
                   'kex': 'psk_dhe_ke'}}
KEX = {'classical': 'dhe', 'pqc': 'dhe', 'qkd': 'psk_ke', 'pqc-qkd': 'psk_dhe_ke'}
WRONG = {'classical': 'pqc', 'pqc': 'classical', 'qkd': 'pqc-qkd', 'pqc-qkd': 'qkd'}
PROFILE_FILE = os.environ.get('FAKE_GATE_PROFILE_FILE')  # remembers the prepared profile
cmd = sys.argv[1] if len(sys.argv) > 1 else ''


def out(obj, code=0):
    print(json.dumps(obj))
    sys.exit(code)


if any(c in cmd for c in ';&|`$<>\n'):
    out({'ok': False, 'error': 'forbidden characters'}, 2)
parts = cmd.split()
if not parts or parts[0] not in SPEC or len(parts) - 1 != len(SPEC[parts[0]]):
    out({'ok': False, 'error': 'not allowed'}, 2)
verb, args = parts[0], parts[1:]
for a, k in zip(args, SPEC[verb]):
    if not re.match(P[k], a):
        out({'ok': False, 'error': f'bad {k}'}, 2)
if mode == 'busy':
    out({'ok': False, 'verb': verb, 'error': 'busy'}, 3)
if verb == 'status':
    out({'ok': True, 'verb': 'status', 'gate_version': ver, 'vma_utc': '2026-11-18T00:00:00Z',
         'current_profile': 'classical', 'core_up': True, 'maintenance': False, 'busy': False})
if verb == 'prepare':
    if mode == 'prepfail':
        out({'ok': False, 'verb': 'prepare', 'error': 'rebuild failed'}, 1)
    prof = args[0]
    ev = dict(TLS[WRONG[prof] if mode == 'wrongtls' else prof])
    if not v12:
        ev = {k: ev[k] for k in ('protocol', 'group', 'signature', 'verification')}
    if PROFILE_FILE:
        open(PROFILE_FILE, 'w').write(prof)
    out({'ok': True, 'verb': 'prepare', 'run_id': args[1], 'profile': prof,
         'profile_verified': mode != 'unverified', 'ready_utc': '2026-11-18T00:00:01Z',
         'core_rebuilt': True, 'baseline': {'amf_registered_ues': 0, 'smf_sessions': 0},
         'tls_evidence': ev,
         'subscribers': {'count': 100, 'first': '001011234567891', 'last': '001011234567990'},
         **({'conn_policy': {'max_age_s': int(os.environ.get('FAKE_GATE_MAX_AGE', '0')),
                             'fresh_per_request': False},
             'startup_policy': {'nrf_warmup_s': 0, 'nf_warmup_s': 10},
             'qkdn': ({'healthy': True, 'kme_pool': {'a': 1000}} if prof in ('qkd', 'pqc-qkd') else None)}
            if v12 else {}),
         **(v13_prepare(prof) if v13 else {})})
def v12_post():
    prof = open(PROFILE_FILE).read() if PROFILE_FILE else 'classical'
    kex = KEX[prof] if mode != 'wrongkex' else ('psk_dhe_ke' if KEX[prof] == 'dhe' else 'dhe')
    qkd = prof in ('qkd', 'pqc-qkd')
    psk_no = 1 if mode == 'fallback' else 0
    by_kex = {kex: 11}
    if psk_no:
        by_kex['dhe'] = by_kex.get('dhe', 0) + 1
    return {'tls_handshakes': {'total': sum(by_kex.values()), 'by_kex': by_kex, 'failed': 0,
                               'other_cipher': 0, 'psk_yes': 11 if qkd else 0,
                               'psk_no': (0 if qkd else 11) + psk_no},
            'qkd': ({'keys_consumed': 11, 'prefetched': 13, 'key_request_failures': 0,
                     'no_prefetched_key': 0, 'certificate_refused': 0,
                     'fallback_handshakes': psk_no} if qkd else None),
            **({'qkdn_resources_file': '/x/monitor/qkdn-resources.csv',
                'km_traffic_file': '/x/monitor/km-bytes.csv'} if qkd else {})}


def post_tls_qkd():
    body = v12_post() if v12 else {}
    if v13:
        prof = open(PROFILE_FILE).read() if PROFILE_FILE else 'classical'
        extra = v13_post(prof)
        kme = extra.pop('kme_latency_ms')
        if body.get('qkd') is not None:
            body['qkd'] = dict(body['qkd'], kme_latency_ms=kme)
        body.update(extra)
    return body


if verb == 'post-check':
    exp = int(args[3])
    got = exp if mode != 'mismatch' else exp - 1
    out({'ok': True, 'verb': 'post-check', 'run_id': args[0], 'window': [args[1], args[2]],
         'sessions': {'established': got, 'released': got,
                      'paired': got if os.environ.get('FAKE_GATE_PAIRED') == 'count' else True,
                      'expected': exp, 'match': got == exp,
                      'unmatched_established': [], 'unmatched_released': []},
         'counters_after': {'amf_registered_ues': 0, 'smf_sessions': 0, 'zero': True},
         **post_tls_qkd(),
         **({'sbi_bytes_file': '/x/monitor/sbi-bytes.csv', 'sbi_pcap_file': '/x/monitor/sbi.pcap',
             'capture_drops': int(os.environ['FAKE_GATE_DROPS'])}
            if 'FAKE_GATE_DROPS' in os.environ else {}),
         'warnings': ['capture drops'] if os.environ.get('FAKE_GATE_DROPS', '0') != '0' else []})
if verb == 'logs':
    if not v12:
        out({'ok': False, 'error': 'not allowed'}, 2)
    out({'ok': True, 'verb': 'logs', 'source': args[0], 'window': [args[1], args[2]],
         'lines': ['2026-11-26T00:00:00.000Z [sbi] INFO: [SBI-TLS] Handshake completed: TLS=TLSv1.3'],
         'line_count': 1, 'truncated': False, 'redacted': 0})
if verb == 'abort':
    out({'ok': True, 'verb': 'abort', 'run_id': args[0]})
