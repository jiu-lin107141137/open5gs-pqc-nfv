#!/usr/bin/env python3
"""Fake VM A gate for tests: same argument rules and JSON shapes as
docs/VMA-GATE-INTERFACE.md.  argv[1] plays the role of $SSH_ORIGINAL_COMMAND.
FAKE_GATE_MODE: ok | unverified | mismatch | busy | prepfail."""
import json
import os
import re
import sys

P = {'profile': r'^(classical|pqc)$', 'run_id': r'^[a-z0-9][a-z0-9-]{5,80}$',
     'utc': r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$', 'int': r'^\d{1,7}$'}
SPEC = {'status': [], 'prepare': ['profile', 'run_id'],
        'post-check': ['run_id', 'utc', 'utc', 'int'], 'abort': ['run_id']}
mode = os.environ.get('FAKE_GATE_MODE', 'ok')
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
    out({'ok': True, 'verb': 'status', 'gate_version': os.environ.get('FAKE_GATE_VERSION', '1'), 'vma_utc': '2026-11-18T00:00:00Z',
         'current_profile': 'classical', 'core_up': True, 'maintenance': False, 'busy': False})
if verb == 'prepare':
    if mode == 'prepfail':
        out({'ok': False, 'verb': 'prepare', 'error': 'rebuild failed'}, 1)
    out({'ok': True, 'verb': 'prepare', 'run_id': args[1], 'profile': args[0],
         'profile_verified': mode != 'unverified', 'ready_utc': '2026-11-18T00:00:01Z',
         'core_rebuilt': True, 'baseline': {'amf_registered_ues': 0, 'smf_sessions': 0},
         'tls_evidence': ({'protocol': 'TLSv1.3', 'group': 'X25519', 'signature': 'rsa_pss_rsae_sha256',
                           'verification': 'OK'}
                          if (args[0] == 'classical') != (mode == 'wrongtls') else
                          {'protocol': 'TLSv1.3', 'group': 'X25519MLKEM768', 'signature': 'mldsa65',
                           'verification': 'OK'}),
         'subscribers': {'count': 100, 'first': '001011234567891', 'last': '001011234567990'}})
if verb == 'post-check':
    exp = int(args[3])
    got = exp if mode != 'mismatch' else exp - 1
    out({'ok': True, 'verb': 'post-check', 'run_id': args[0], 'window': [args[1], args[2]],
         'sessions': {'established': got, 'released': got,
                      'paired': got if os.environ.get('FAKE_GATE_PAIRED') == 'count' else True,
                      'expected': exp, 'match': got == exp,
                      'unmatched_established': [], 'unmatched_released': []},
         'counters_after': {'amf_registered_ues': 0, 'smf_sessions': 0, 'zero': True},
         **({'sbi_bytes_file': '/x/monitor/sbi-bytes.csv', 'sbi_pcap_file': '/x/monitor/sbi.pcap',
             'capture_drops': int(os.environ['FAKE_GATE_DROPS'])}
            if 'FAKE_GATE_DROPS' in os.environ else {}),
         'warnings': ['capture drops'] if os.environ.get('FAKE_GATE_DROPS', '0') != '0' else []})
if verb == 'abort':
    out({'ok': True, 'verb': 'abort', 'run_id': args[0]})
