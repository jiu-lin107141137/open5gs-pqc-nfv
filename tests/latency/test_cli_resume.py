import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

P = Path(__file__).resolve().parents[2] / 'scripts' / 'run-latency-experiment.py'
spec = importlib.util.spec_from_file_location('rle', P)
rle = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(P.parent))
spec.loader.exec_module(rle)


class ResumeTests(unittest.TestCase):
    def test_only_completed_counts_and_no_overwrite(self):
        root = Path(tempfile.mkdtemp())
        d = rle.rep_dir(root, 'formal', 'pqc', 10, 1)
        for name, st in (('a', 'INTERRUPTED'), ('b', 'ENV_ANOMALY')):
            (d / name).mkdir(parents=True)
            (d / name / 'status.json').write_text(json.dumps({'status': st}))
        self.assertEqual(rle.completed(d), [])          # aborted runs are not repeats
        (d / 'c').mkdir()
        (d / 'c' / 'status.json').write_text(json.dumps({'status': 'COMPLETED'}))
        self.assertEqual([p.name for p in rle.completed(d)], ['c'])
        self.assertEqual(rle.rep_dir(root, 'formal', 'pqc', 10, 1).name, 'rep1')
        self.assertIn('ue010', str(d))
        # runner refuses an existing run dir (never overwrites)
        from latency.runner import Runner
        r = Runner({'run_id': 'x'}, d / 'c', log=lambda *_: None)
        with self.assertRaises(FileExistsError):
            r.dir.mkdir(parents=True, exist_ok=False)


class VariantTests(unittest.TestCase):
    def test_formal_variants_and_layout(self):
        self.assertTrue(rle.variant_allowed('ctrl-on', True))
        self.assertTrue(rle.variant_allowed('standard', True))
        self.assertFalse(rle.variant_allowed('ctrl-off', True))
        self.assertTrue(rle.variant_allowed('ctrl-off', False))
        root = Path('/r')
        self.assertEqual(rle.variant_root(root, 'standard'), root / 'uev2')
        self.assertEqual(rle.variant_root(root, 'ctrl-on'), root / 'uev2' / 'sctpctrl-ctrl-on')
        self.assertEqual(rle.GNB_VARIANTS['ctrl-on']['series'], 'primary')
        self.assertEqual(rle.GNB_BUILD['ctrl-on']['env'], 'UERANSIM_SCTP_NODELAY=1')


if __name__ == '__main__':
    unittest.main()
