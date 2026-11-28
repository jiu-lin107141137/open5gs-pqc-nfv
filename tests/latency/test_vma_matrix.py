import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'scripts'))
from latency import matrix as mx  # noqa: E402
from latency.vma import GateError, VmaGate, to_gate_utc  # noqa: E402

FAKE = [sys.executable, str(HERE / 'fake_gate.py')]
RID = 'formal-classical-ctrl-on-ue010-r1-20261118-220000'


def gate(tmp, mode='ok'):
    os.environ['FAKE_GATE_MODE'] = mode
    return VmaGate('h', 'u', 'k', 'kh', Path(tmp) / 'calls.jsonl', ssh_cmd=FAKE)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_ok_path_and_log(self):
        g = gate(self.tmp)
        self.assertEqual(g.status()['gate_version'], '1')
        self.assertTrue(g.prepare('classical', RID, 10)['profile_verified'])
        pc = g.post_check(RID, '2026-11-18T13:25:37.025489+00:00', '2026-11-18T13:26:41.97+00:00', 600)
        self.assertTrue(pc['sessions']['match'])
        lines = (Path(self.tmp) / 'calls.jsonl').read_text().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(json.loads(lines[2])['request'].split()[0], 'post-check')

    def test_rejections(self):
        with self.assertRaises(GateError):
            gate(self.tmp, 'unverified').prepare('pqc', RID, 10)
        with self.assertRaises(GateError):
            gate(self.tmp, 'mismatch').post_check(RID, '2026-11-18T00:00:00Z', '2026-11-18T00:01:00Z', 5)
        with self.assertRaises(GateError):
            gate(self.tmp, 'busy').status()
        with self.assertRaises(GateError):
            gate(self.tmp, 'prepfail').prepare('pqc', RID, 10)
        with self.assertRaises(GateError):   # subscribers 100 < 101 requested
            gate(self.tmp).prepare('pqc', RID, 101)

    def test_tls_evidence_must_match_profile(self):
        from latency.vma import tls_evidence_problems
        self.assertTrue(gate(self.tmp).prepare('pqc', RID, 10))
        self.assertTrue(gate(self.tmp).prepare('classical', RID, 10))
        with self.assertRaises(GateError):               # VM A says verified but evidence is wrong
            gate(self.tmp, 'wrongtls').prepare('pqc', RID, 10)
        with self.assertRaises(GateError):
            gate(self.tmp, 'wrongtls').prepare('classical', RID, 10)
        ok = {'protocol': 'TLSv1.3', 'group': 'X25519MLKEM768', 'signature': 'ML-DSA-65', 'verification': 'OK'}
        self.assertEqual(tls_evidence_problems('pqc', ok), [])          # spelling variants accepted
        self.assertTrue(tls_evidence_problems('pqc', dict(ok, group='X25519')))
        self.assertTrue(tls_evidence_problems('classical', dict(ok)))
        self.assertTrue(tls_evidence_problems('pqc', None))

    def test_paired_count_form(self):
        os.environ['FAKE_GATE_PAIRED'] = 'count'
        try:
            pc = gate(self.tmp).post_check(RID, '2026-11-18T00:00:00Z', '2026-11-18T00:01:00Z', 60)
            self.assertEqual(pc['sessions']['paired'], 60)
            with self.assertRaises(GateError):      # count form with mismatch still rejected
                gate(self.tmp, 'mismatch').post_check(RID, '2026-11-18T00:00:00Z',
                                                      '2026-11-18T00:01:00Z', 60)
        finally:
            os.environ.pop('FAKE_GATE_PAIRED')

    def test_local_validation_and_forbidden(self):
        g = gate(self.tmp)
        for bad in [('prepare', 'tls13', RID), ('prepare', 'pqc', 'BAD!'), ('rm', '-rf'),
                    ('post-check', RID, 'x', 'y', '1')]:
            with self.assertRaises(ValueError):
                g.call(*bad)
        for s in ('ls', 'status; id', 'bash', 'status && id'):
            self.assertEqual(g.raw(s)['exit'], 2, s)
        self.assertEqual(to_gate_utc('2026-11-18T13:25:37.025489+00:00'), '2026-11-18T13:25:37.025489Z')


class MatrixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_plan_order_and_tamper(self):
        p = mx.make_plan([1, 10], 3, 300, 10, 'ctrl-on', 'formal')
        seq = [(e['ues'], e['rep'], e['profile'][0]) for e in p['entries']]
        self.assertEqual(seq[:6], [(1, 1, 'c'), (1, 1, 'p'), (1, 2, 'p'), (1, 2, 'c'), (1, 3, 'c'), (1, 3, 'p')])
        self.assertEqual(len(p['entries']), 12)
        f = self.tmp / 'plan.json'
        f.write_text(json.dumps(p))
        self.assertEqual(mx.load_plan(f)['sha256'], p['sha256'])
        p['entries'][0]['profile'] = 'pqc'
        f.write_text(json.dumps(p))
        with self.assertRaises(ValueError):
            mx.load_plan(f)

    def runner(self, statuses):
        calls = []

        def run_fn(e, run_id, prep):
            d = self.tmp / 'runs' / f'{e["profile"]}-{e["ues"]}-{e["rep"]}' / run_id
            d.mkdir(parents=True)
            st = statuses.pop(0) if statuses else 'COMPLETED'
            (d / 'status.json').write_text(json.dumps({'status': st}))
            calls.append(run_id)
            return {'status': st, 'run_dir': str(d), 't0_utc': '2026-11-18T00:00:00+00:00',
                    'end_utc': '2026-11-18T00:05:05+00:00', 'pdu_ok_count': 60}
        rep = lambda e: self.tmp / 'runs' / f'{e["profile"]}-{e["ues"]}-{e["rep"]}'
        return run_fn, rep, calls

    def test_happy_resume_and_max_runs(self):
        plan = mx.make_plan([10], 2, 300, 10, 'ctrl-on', 'formal')
        run_fn, rep, calls = self.runner([])
        r = mx.run_matrix(plan, gate(self.tmp), rep, run_fn, lambda e: [], lambda *_: None, max_runs=2)
        self.assertEqual(r['stopped'], 'max_runs')
        self.assertEqual(len(calls), 2)
        r = mx.run_matrix(plan, gate(self.tmp), rep, run_fn, lambda e: [], lambda *_: None)
        self.assertIsNone(r['stopped'])
        self.assertEqual(len(calls), 4)                    # first two skipped as done
        vj = json.loads(next((self.tmp / 'runs').glob('*/*/vma.json')).read_text())
        self.assertTrue(vj['vma_ok'])

    def test_other_plans_runs_not_reused(self):
        old = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal')
        run_fn, rep, calls = self.runner([])
        mx.run_matrix(old, gate(self.tmp), rep, run_fn, lambda e: [], lambda *_: None)
        self.assertEqual(len(calls), 2)
        new = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal', conn_max_age_s=0)
        self.assertNotEqual(new['sha256'], old['sha256'])
        os.environ['FAKE_GATE_VERSION'] = '1.2.0'
        import time
        time.sleep(1.1)                                    # run_id has 1 s resolution
        try:
            r = mx.run_matrix(new, gate(self.tmp), rep, run_fn, lambda e: [], lambda *_: None)
        finally:
            os.environ.pop('FAKE_GATE_VERSION')
        self.assertIsNone(r['stopped'])
        self.assertEqual(len(calls), 4)                    # same directories, new plan -> run again

    def test_sbi_fields_recorded_and_flagged_not_stopping(self):
        import os
        plan = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal')
        old = dict(os.environ)
        try:
            os.environ.update(FAKE_GATE_VERSION='1.1.0', FAKE_GATE_DROPS='3')
            run_fn, rep, calls = self.runner([])
            r = mx.run_matrix(plan, gate(self.tmp), rep, run_fn, lambda e: [], lambda *_: None)
            self.assertIsNone(r['stopped'])                # record-and-flag
            self.assertEqual(len(calls), 2)
            vj = json.loads(next((self.tmp / 'runs').glob('*/*/vma.json')).read_text())
            self.assertTrue(vj['vma_ok'])
            self.assertIn('sbi_capture_drops', vj['flags'])
            self.assertEqual(vj['post_check']['capture_drops'], 3)
            # gate 1.1 without SBI fields -> flagged as missing
            from latency.vma import post_check_flags
            self.assertEqual(post_check_flags({'gate_version': '1.1.0'}, {}),
                             ['sbi_files_missing', 'sbi_capture_drops_unknown'])
            self.assertEqual(post_check_flags({'gate_version': '1.0.0'}, {}), [])
            self.assertEqual(post_check_flags({'gate_version': '1.1.0'},
                             {'sbi_bytes_file': 'a', 'sbi_pcap_file': 'b', 'capture_drops': 0}), [])
        finally:
            os.environ.clear(); os.environ.update(old)

    def test_stop_on_post_check_mismatch_not_counted(self):
        plan = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal')
        run_fn, rep, calls = self.runner([])
        r = mx.run_matrix(plan, gate(self.tmp, 'mismatch'), rep, run_fn, lambda e: [], lambda *_: None)
        self.assertEqual(r['stopped'], 'post-check')
        self.assertEqual(len(calls), 1)
        d = Path(next((self.tmp / 'runs').glob('*/*/vma.json'))).parent
        self.assertFalse(mx.run_done(d))                   # COMPLETED but not a valid repeat

    def test_stop_on_run_failure_calls_abort(self):
        plan = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal')
        run_fn, rep, calls = self.runner(['ENV_ANOMALY'])
        r = mx.run_matrix(plan, gate(self.tmp), rep, run_fn, lambda e: [], lambda *_: None)
        self.assertEqual((r['stopped'], r['status']), ('run', 'ENV_ANOMALY'))
        vj = json.loads(next((self.tmp / 'runs').glob('*/*/vma.json')).read_text())
        self.assertTrue(vj['abort']['ok'])

    def test_stop_on_prepare_and_preflight(self):
        plan = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal')
        run_fn, rep, calls = self.runner([])
        r = mx.run_matrix(plan, gate(self.tmp, 'unverified'), rep, run_fn, lambda e: [], lambda *_: None)
        self.assertEqual(r['stopped'], 'prepare')
        self.assertTrue(r['abort']['ok'])                 # monitoring on VM A closed
        r = mx.run_matrix(plan, gate(self.tmp), rep, run_fn, lambda e: ['bridge lost IP'], lambda *_: None)
        self.assertEqual(r['stopped'], 'preflight')
        self.assertEqual(calls, [])


class FourProfileTests(unittest.TestCase):
    """Gate 1.2 (docs/VMA-GATE-1.2.md): qkd / pqc-qkd profiles, TLS/QKD accounting."""
    ALL = ('classical', 'pqc', 'qkd', 'pqc-qkd')

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = dict(os.environ)
        os.environ.update(FAKE_GATE_VERSION='1.2.0', FAKE_GATE_DROPS='0',
                          FAKE_GATE_PROFILE_FILE=str(self.tmp / 'prof'))

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)

    def test_williams_plan(self):
        p = mx.make_plan([1, 10, 20], 3, 300, 10, 'ctrl-on', 'formal', self.ALL, 60)
        self.assertEqual(len(p['entries']), 36)
        self.assertEqual((p['version'], p['profiles'], p['conn_max_age_s']), (2, list(self.ALL), 60))
        blocks = [tuple(e['profile'] for e in p['entries'][i:i + 4]) for i in range(0, 36, 4)]
        for b in blocks:
            self.assertEqual(sorted(b), sorted(self.ALL))
        # 4 consecutive blocks: every profile once in every position, every ordered pair adjacent once
        rows = blocks[:4]
        for pos in range(4):
            self.assertEqual(sorted(r[pos] for r in rows), sorted(self.ALL))
        pairs = [(r[i], r[i + 1]) for r in rows for i in range(3)]
        self.assertEqual(len(pairs), len(set(pairs)), pairs)
        self.assertEqual(len(pairs), 12)
        # two-profile plans are unchanged (version 1, no new keys)
        p2 = mx.make_plan([10], 2, 300, 10, 'ctrl-on', 'formal')
        self.assertEqual(p2['version'], 1)
        self.assertNotIn('profiles', p2)
        for bad in (('classical', 'qkd', 'pqc'), ('classical', 'tls13'), ('qkd', 'qkd')):
            with self.assertRaises(ValueError):
                mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal', bad)

    def test_tls_evidence_all_profiles(self):
        from latency.vma import tls_evidence_problems
        os.environ['FAKE_GATE_MODE'] = 'ok'
        g = VmaGate('h', 'u', 'k', 'kh', self.tmp / 'calls.jsonl', ssh_cmd=FAKE)
        for prof in self.ALL:
            self.assertTrue(g.prepare(prof, RID, 10, gate_v12=True)['profile_verified'])
        os.environ['FAKE_GATE_MODE'] = 'wrongtls'
        for prof in self.ALL:
            with self.assertRaises(GateError):
                g.prepare(prof, RID, 10, gate_v12=True)
        q = {'protocol': 'TLSv1.3', 'group': 'none', 'signature': 'none', 'verification': 'psk',
             'cipher': 'TLS_AES_256_GCM_SHA384', 'psk': 'yes', 'kex': 'psk_ke'}
        self.assertEqual(tls_evidence_problems('qkd', q), [])
        self.assertTrue(tls_evidence_problems('qkd', dict(q, group='X25519')))      # (EC)DHE used
        self.assertTrue(tls_evidence_problems('qkd', dict(q, kex='psk_dhe_ke')))
        self.assertTrue(tls_evidence_problems('pqc-qkd', q))
        self.assertTrue(tls_evidence_problems('qkd', dict(q, cipher='TLS_AES_128_GCM_SHA256')))
        c = {'protocol': 'TLSv1.3', 'group': 'x25519', 'signature': 'rsa_pss_rsae_sha256',
             'verification': 'OK', 'cipher': 'TLS_AES_256_GCM_SHA384', 'psk': 'no', 'kex': 'dhe'}
        self.assertEqual(tls_evidence_problems('classical', c, True), [])            # lower-case x25519
        self.assertTrue(tls_evidence_problems('classical', dict(c, psk='yes'), True))
        legacy = {k: c[k] for k in ('protocol', 'group', 'signature', 'verification')}
        self.assertEqual(tls_evidence_problems('classical', legacy), [])            # gate 1.1 still ok
        self.assertTrue(tls_evidence_problems('classical', legacy, True))           # 1.2 needs cipher/kex

    def test_qkd_needs_gate_12_and_conn_policy(self):
        os.environ['FAKE_GATE_MODE'] = 'ok'
        g = VmaGate('h', 'u', 'k', 'kh', self.tmp / 'calls.jsonl', ssh_cmd=FAKE)
        with self.assertRaises(GateError):
            g.prepare('qkd', RID, 10)                                   # gate 1.1 cannot run qkd
        with self.assertRaises(GateError):
            g.prepare('classical', RID, 10, conn_max_age_s=60)          # plan fixes age, gate 1.1
        g.prepare('qkd', RID, 10, gate_v12=True, conn_max_age_s=0)
        with self.assertRaises(GateError):
            g.prepare('qkd', RID, 10, gate_v12=True, conn_max_age_s=60)  # VM A runs 0

    def _matrix(self, mode, profiles=('qkd', 'pqc-qkd', 'classical', 'pqc')):
        os.environ['FAKE_GATE_MODE'] = mode
        plan = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal', profiles, 0)
        mt = MatrixTests()
        mt.tmp = Path(tempfile.mkdtemp(dir=self.tmp))     # fresh results tree per matrix
        run_fn, rep, calls = mt.runner([])
        g = VmaGate('h', 'u', 'k', 'kh', self.tmp / 'calls.jsonl', ssh_cmd=FAKE)
        r = mx.run_matrix(plan, g, rep, run_fn, lambda e: [], lambda *_: None)
        flags = {json.loads(f.read_text())['plan_entry']['profile']: json.loads(f.read_text())['flags']
                 for f in (mt.tmp / 'runs').glob('*/*/vma.json')}
        return r, flags

    def test_matrix_clean_four_profiles(self):
        r, flags = self._matrix('ok')
        self.assertIsNone(r['stopped'])
        self.assertEqual(flags, {p: [] for p in self.ALL})

    def test_fallback_and_kex_mismatch_flagged_not_stopping(self):
        r, flags = self._matrix('fallback')
        self.assertIsNone(r['stopped'])
        for p in ('qkd', 'pqc-qkd'):
            self.assertIn('qkd_fallback', flags[p])
        self.assertIn('tls_kex_mismatch', flags['qkd'])
        self.assertNotIn('qkd_fallback', flags['classical'])
        r, flags = self._matrix('wrongkex')
        self.assertTrue(all('tls_kex_mismatch' in f for f in flags.values()), flags)

    def test_logs_read_only_verb(self):
        os.environ['FAKE_GATE_MODE'] = 'ok'
        g = VmaGate('h', 'u', 'k', 'kh', self.tmp / 'calls.jsonl', ssh_cmd=FAKE)
        j = g.logs('amf', '2026-11-26T08:54:00Z', '2026-11-26T09:00:00+00:00')
        self.assertEqual((j['source'], j['line_count']), ('amf', 1))
        for bad in (('db', '2026-11-26T08:54:00Z', '2026-11-26T09:00:00Z'),          # not a source
                    ('amf', '2026-11-26T08:00:00Z', '2026-11-26T09:00:01Z'),         # > 3600 s
                    ('amf', '2026-11-26T09:00:00Z', '2026-11-26T08:00:00Z'),         # reversed
                    ('../etc/shadow', '2026-11-26T08:54:00Z', '2026-11-26T09:00:00Z')):
            with self.assertRaises(ValueError):
                g.logs(*bad)
        os.environ['FAKE_GATE_VERSION'] = '1.1.1'                                  # old gate refuses
        with self.assertRaises(GateError):
            g.logs('amf', '2026-11-26T08:54:00Z', '2026-11-26T09:00:00Z')

    def test_flags_from_partial_evidence(self):
        from latency.vma import post_check_flags
        st = {'gate_version': '1.2.0'}
        base = {'sbi_bytes_file': 'a', 'sbi_pcap_file': 'b', 'capture_drops': 0}
        self.assertEqual(post_check_flags(st, base, 'qkd'), ['tls_handshakes_missing'])
        hs = {'by_kex': {'psk_ke': 11}, 'failed': 0, 'other_cipher': 0, 'psk_yes': 11, 'psk_no': 0}
        self.assertEqual(post_check_flags(st, dict(base, tls_handshakes=hs), 'qkd'),
                         ['qkd_evidence_missing'])
        q = {'keys_consumed': 10, 'key_request_failures': 1, 'no_prefetched_key': 0,
             'certificate_refused': 0, 'fallback_handshakes': 0}
        self.assertEqual(post_check_flags(st, dict(base, tls_handshakes=hs, qkd=q), 'qkd'),
                         ['qkd_key_failures', 'qkd_key_count_mismatch', 'qkdn_files_missing'])
        hs_c = dict(hs, by_kex={'dhe': 11}, psk_yes=1, psk_no=10)
        self.assertEqual(post_check_flags(st, dict(base, tls_handshakes=hs_c), 'classical'),
                         ['unexpected_psk'])
        # gate 1.1 never reports the 1.2 fields: no TLS flags
        self.assertEqual(post_check_flags({'gate_version': '1.1.0'}, base, 'pqc'), [])


class Gate13Tests(unittest.TestCase):
    """Gate 1.3 (docs/VMA-GATE-1.2.md section 10): cpuset isolation, QKDN readiness."""
    ALL = ('classical', 'pqc', 'qkd', 'pqc-qkd')
    RP = {'core_cpuset': '0-2', 'qkdn_cpuset': '3-5', 'qkdn_running': 'all_profiles',
          'qkdn_min_link_bits': 16384}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = dict(os.environ)
        os.environ.update(FAKE_GATE_VERSION='1.3.0', FAKE_GATE_DROPS='0',
                          FAKE_GATE_PROFILE_FILE=str(self.tmp / 'prof'))

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)

    def _gate(self, mode='ok'):
        os.environ['FAKE_GATE_MODE'] = mode
        return VmaGate('h', 'u', 'k', 'kh', self.tmp / 'calls.jsonl', ssh_cmd=FAKE)

    def test_plan_v3_carries_policy_in_hash(self):
        p = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal', self.ALL, 60, self.RP)
        self.assertEqual((p['version'], p['resource_policy']), (3, self.RP))
        q = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal', self.ALL, 60,
                         dict(self.RP, core_cpuset='0-3'))
        self.assertNotEqual(p['sha256'], q['sha256'])

    def test_prepare_checks_cpuset_and_pool(self):
        kw = dict(gate_v12=True, conn_max_age_s=0, resource_policy=self.RP)
        for prof in self.ALL:
            self._gate().prepare(prof, RID, 10, gate_v13=True, **kw)
        with self.assertRaises(GateError):
            self._gate().prepare('qkd', RID, 10, gate_v13=False, **kw)        # old gate
        with self.assertRaisesRegex(GateError, 'cpuset amf'):
            self._gate('cpusetwrong').prepare('classical', RID, 10, gate_v13=True, **kw)
        with self.assertRaisesRegex(GateError, 'pool not ready'):
            self._gate('poolnotready').prepare('pqc-qkd', RID, 10, gate_v13=True, **kw)
        # the pool threshold only gates QKD profiles
        self._gate('poolnotready').prepare('pqc', RID, 10, gate_v13=True, **kw)
        os.environ['FAKE_GATE_CORE_CPUSET'] = '0-3'                           # gate prepare lost it
        with self.assertRaisesRegex(GateError, 'cpuset db'):
            self._gate().prepare('pqc', RID, 10, gate_v13=True, **kw)

    def test_matrix_v3_clean_and_stops_on_lost_cpuset(self):
        for mode, stopped in (('ok', None), ('cpusetwrong', 'prepare')):
            os.environ['FAKE_GATE_MODE'] = mode
            plan = mx.make_plan([10], 1, 300, 10, 'ctrl-on', 'formal', self.ALL, 0, self.RP)
            mt = MatrixTests()
            mt.tmp = Path(tempfile.mkdtemp(dir=self.tmp))
            run_fn, rep, calls = mt.runner([])
            g = VmaGate('h', 'u', 'k', 'kh', self.tmp / 'calls.jsonl', ssh_cmd=FAKE)
            r = mx.run_matrix(plan, g, rep, run_fn, lambda e: [], lambda *_: None)
            self.assertEqual(r['stopped'], stopped)
            if stopped is None:
                flags = [json.loads(f.read_text())['flags'] for f in (mt.tmp / 'runs').glob('*/*/vma.json')]
                self.assertEqual(flags, [[]] * 4)

    def test_window_flags(self):
        from latency.vma import post_check_flags
        st = {'gate_version': '1.3.0'}
        g = self._gate('kmeslow')
        g.prepare('pqc-qkd', RID, 10, gate_v12=True, conn_max_age_s=0,
                  resource_policy=self.RP, gate_v13=True)
        pc = g.post_check(RID, '2026-11-18T13:25:37+00:00', '2026-11-18T13:30:37+00:00', 600)
        f = post_check_flags(st, pc, 'pqc-qkd')
        self.assertIn('kme_slow', f)
        self.assertIn('sbi_slow_responses', f)
        self.assertEqual(post_check_flags(st, {}, 'classical'),
                         ['sbi_files_missing', 'sbi_capture_drops_unknown', 'tls_handshakes_missing',
                          'cpuset_unverified', 'qkdn_health_missing', 'sbi_events_missing'])
        ok = {'resource_policy': {'cpuset_changed': True},
              'qkdn_health': {'not_online_samples': 2},
              'sbi_events': {'slow_responses': 0, 'buffered_input_releases': 1,
                             'connection_timer_expired': 3, 'smf_unhandled_sbi_events': 4}}
        from latency.vma import _gate13_flags
        self.assertEqual(_gate13_flags('classical', ok),
                         ['cpuset_changed', 'qkdn_degraded', 'sbi_timeouts', 'smf_stuck_context'])


if __name__ == '__main__':
    unittest.main()
