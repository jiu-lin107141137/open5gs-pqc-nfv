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


if __name__ == '__main__':
    unittest.main()
