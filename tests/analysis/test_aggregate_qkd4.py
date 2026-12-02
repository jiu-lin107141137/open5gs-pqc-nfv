"""aggregate_qkd4.py on a synthetic four-profile matrix with gate 1.2 evidence layout.

Run with the analysis venv:  ~/venvs/latency-analysis/bin/python -m unittest tests/analysis/test_aggregate_qkd4.py
"""
import csv
import datetime as dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/analysis/aggregate_qkd4.py'
PROFILES = ('classical', 'pqc', 'qkd', 'pqc-qkd')
KEX = {'classical': 'dhe', 'pqc': 'dhe', 'qkd': 'psk_ke', 'pqc-qkd': 'psk_dhe_ke'}
NFS = ('amf', 'ausf', 'udm', 'udr', 'pcf', 'smf', 'bsf', 'nrf', 'nssf')
SHA = 'f' * 64
DUR = 20                       # short synthetic window (s)
BASE_LAT = {'classical': 18.0, 'pqc': 19.0, 'qkd': 17.0, 'pqc-qkd': 20.0}
FIRST_LAT = {'classical': 45.0, 'pqc': 50.0, 'qkd': 440.0, 'pqc-qkd': 660.0}
PDU_EXTRA_MS = 10.0           # PDU Session established this long after the Accept


def iso(t, z=False):
    s = dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()
    return s.replace('+00:00', 'Z') if z else s


def make_run(vmb, vma, prof, n, rep, t0, flags=()):
    rid = f'formal-{prof}-ctrl-on-ue{n:03d}-r{rep}-x{int(t0)}'
    d = vmb / prof / f'ue{n:03d}' / f'rep{rep}' / rid
    d.mkdir(parents=True)
    (d / 'status.json').write_text(json.dumps({'status': 'COMPLETED'}))
    (d / 'metadata.json').write_text(json.dumps({'t0_utc': iso(t0), 'duration_s': float(DUR)}))
    (d / 'summary.json').write_text(json.dumps({'valid_for_formal_analysis': True, 'flags': [],
                                                'schedule_gate': {'observed_p99_ms': 10.0}}))
    (d / 'vma.json').write_text(json.dumps({
        'plan_sha256': SHA, 'vma_ok': True, 'flags': list(flags), 'plan_entry': {'idx': 1},
        'status_before': {'gate_version': '1.2.0'},
        'prepare': {'tls_evidence': {'group': 'x', 'kex': KEX[prof]}, 'conn_policy': {'max_age_s': 60}},
        'post_check': {'capture_drops': 0, 'km_capture_drops': 0, 'tls_handshakes': {'total': 1},
                       'qkd': {'keys_consumed': 1} if 'qkd' in prof else None}}))
    rows = []
    for u in range(n):
        for k in range(2):                              # initial at u s, rereg 10 s later
            tr = t0 + u * 0.5 + k * 10
            lat = FIRST_LAT[prof] if (u == 0 and k == 0) else BASE_LAT[prof] + u * 0.1 + rep * 0.2
            rows.append({'ue': f'imsi-{u}', 'kind': 'initial' if k == 0 else 'rereg', 'slot_k': k,
                         'first_request_utc': iso(tr), 'latency_ms': lat,
                         'pdu_ok_utc': iso(tr + (lat + PDU_EXTRA_MS) / 1000), 'attempts': 1, 'result': 'success',
                         'in_window': 1})
    with open(d / 'registrations.csv', 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with open(d / 'resources.csv', 'w', newline='') as f:
        f.write('utc,cpu_busy_pct\n' + ''.join(f'{iso(t0 + i)},5.0\n' for i in range(DUR)))
    mon = vma / 'vma-latency-gate' / rid / 'monitor'
    win = vma / 'vma-latency-gate' / rid / 'window'
    mon.mkdir(parents=True)
    win.mkdir(parents=True)
    extra = 100 if 'pqc' in prof else 0
    with open(mon / 'sbi-bytes.csv', 'w') as f:
        f.write('utc_bin,src_nf,dst_nf,packets,ip_bytes,tcp_payload_bytes,retransmissions,'
                'tcp_payload_unknown_packets,bin_coverage_s\n')
        for i in range(-2, DUR + 2):                     # 2 bins outside on each side
            f.write(f'{iso(int(t0) + i, True)},amf,ausf,10,{1000 + extra},800,,0,1.0\n')
    with open(mon / 'km-bytes.csv', 'w') as f:
        f.write('utc_bin,nf,kme,direction,packets,ip_bytes,tcp_payload_bytes,retransmissions,'
                'tcp_payload_unknown_packets,bin_coverage_s\n')
        for i in range(DUR):
            f.write(f'{iso(int(t0) + i, True)},amf,kme-a,nf_to_kme,1,{512 if "qkd" in prof else 0},0,,0,1.0\n')
    with open(mon / 'resources.csv', 'w') as f:
        f.write('utc,entity,cpu_percent,memory_working_set_bytes,status\n')
        for i in range(DUR):
            for e in NFS + ('upf', 'db', 'tcpdump', 'tcpdump-km', 'host'):
                f.write(f'{iso(t0 + i + 0.5)},{e},{2.0 + (1 if "pqc" in prof else 0)},1000000,ok\n')
    with open(mon / 'qkdn-resources.csv', 'w') as f:
        f.write('utc,entity,cpu_percent,memory_working_set_bytes,status\n')
        for i in range(DUR):
            for e in ('qkdn-manager', 'qkdn-node-a'):
                f.write(f'{iso(t0 + i + 0.5)},{e},3.0,{2**20},ok\n')
    psk = 'yes' if 'qkd' in prof else 'no'
    grp = 'none' if prof == 'qkd' else 'X25519'
    for nf in NFS:
        lines = []
        if nf == 'amf':
            for t in (t0 - 5, t0 + 0.01, t0 + 15, t0 + DUR + 3):   # 2 inside the window
                lines.append(f'{iso(t, True).replace("+00:00", "")} [sbi] INFO: [SBI-TLS] Handshake completed: '
                             f'TLS=TLSv1.3, Group={grp}, Cipher=TLS_AES_256_GCM_SHA384, PSK={psk}, '
                             f'Peer=ausf.open5gs.org, KEX={KEX[prof]}')
                if 'qkd' in prof:
                    lines.append(f'{iso(t, True)} [QKDN-PSK] SBI client connection key identity fingerprint=ab')
        (win / f'{nf}.log').write_text('\n'.join(lines) + ('\n' if lines else ''))
    return rid


class Aggregate4Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        vmb, vma = cls.tmp / 'vmb', cls.tmp / 'vma'
        t = 1_795_000_000.0
        cls.ids = []
        for n in (1, 10):
            for rep in (1, 2, 3):
                for p in PROFILES:
                    cls.ids.append(make_run(vmb, vma, p, n, rep, t))
                    t += 100
        cls.bad = make_run(vmb, vma, 'qkd', 10, 3, t, flags=['qkd_fallback'])  # second qkd rep3 -> excluded
        other = make_run(vmb, vma, 'pqc', 10, 1, t + 100)                   # another plan's run: ignored
        vj = json.loads((vmb / 'pqc/ue010/rep1' / other / 'vma.json').read_text())
        vj['plan_sha256'] = 'e' * 64
        (vmb / 'pqc/ue010/rep1' / other / 'vma.json').write_text(json.dumps(vj))
        plan = cls.tmp / 'plan.json'
        plan.write_text(json.dumps({'sha256': SHA}))
        cls.out = cls.tmp / 'out'
        cls.proc = subprocess.run([sys.executable, str(SCRIPT), '--vmb', str(vmb), '--vma', str(vma),
                                   '--plan', str(plan), '--out', str(cls.out), '--bootstrap', '200',
                                   '--expect-runs', '25'], capture_output=True, text=True)
        cls.res = json.loads(cls.proc.stdout[cls.proc.stdout.index('{'):]) if '{' in cls.proc.stdout else {}

    def test_ran_and_counted(self):
        self.assertIn('runs', self.res, self.proc.stderr[-3000:])
        self.assertEqual((self.res['runs'], self.res['excluded']), (24, 1))
        self.assertEqual(self.res['problems_total'], 0, self.res['problems'])

    def read(self, name):
        with open(self.out / 'tables' / name) as f:
            return list(csv.DictReader(f))

    def test_window_metrics(self):
        runs = {r['run_id']: r for r in self.read('runs.csv')}
        self.assertNotIn(self.bad, runs)
        for rid, r in runs.items():
            prof = r['profile']
            self.assertEqual(int(r['tls_hs']), 2, rid)                 # only the 2 handshakes inside
            self.assertEqual(int(r[f'hs_{KEX[prof]}']), 2)
            self.assertEqual(int(r['sbi_ip_bytes']), DUR * (1000 + (100 if 'pqc' in prof else 0)))
            self.assertAlmostEqual(float(r['km_kib_s']), (512 if 'qkd' in prof else 0) / 1024)
            self.assertEqual(int(r['keys_consumed']), 2 if 'qkd' in prof else 0)
            self.assertAlmostEqual(float(r['cpu_qkdn_sum']), 6.0)
            self.assertAlmostEqual(float(r['cpu_core9_sum']), 9 * (3.0 if 'pqc' in prof else 2.0))

    def test_first_registration_and_contrasts(self):
        first = {r['profile']: r for r in self.read('first_registration.csv')}
        self.assertEqual(set(first), set(PROFILES))
        self.assertEqual(int(first['qkd']['runs']), 6)                 # the extra flagged run is not counted
        self.assertAlmostEqual(float(first['pqc-qkd']['p50_ms']), 660.0)
        con = self.read('latency_contrasts.csv')
        self.assertEqual({r['contrast'] for r in con},
                         {'PQC - Classical', 'QKD - Classical', 'PQC+QKD - Classical', 'PQC+QKD - PQC'})
        rr = [r for r in con if r['kind'] == 'rereg' and r['ues'] == '10' and r['contrast'] == 'PQC - Classical']
        self.assertAlmostEqual(float(rr[0]['diff_mean_ms']), 1.0, places=6)

    def test_outputs(self):
        for f in ('latency_vs_ues_rereg', 'latency_diff_mean_rereg', 'latency_box_rereg', 'first_registration',
                  'sbi_vs_ues', 'cpu_vs_ues', 'handshakes_km_vs_ues', 'handshake_timeline', 'cpu_diff'):
            self.assertTrue((self.out / 'figures' / f'{f}.png').is_file(), f)
        s = (self.out / 'SUMMARY.md').read_text()
        self.assertIn('Excluded runs', s)
        self.assertIn(self.bad, s)

    def test_chinese_figures(self):
        """report_zh.py --qkd4 renders the Chinese thesis figures and captions from the tables."""
        p = subprocess.run([sys.executable, str(ROOT / 'scripts/analysis/report_zh.py'), '--qkd4', str(self.out)],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr[-3000:])
        for f in ('zh_latency_vs_ues_rereg', 'zh_latency_diff_initial', 'zh_latency_cdf_rereg',
                  'zh_first_registration', 'zh_sbi_vs_ues', 'zh_sbi_rate_diff', 'zh_cpu_vs_ues', 'zh_cpu_diff',
                  'zh_handshakes_km_vs_ues', 'zh_handshake_timeline'):
            for ext in ('png', 'svg', 'pdf'):
                self.assertTrue((self.out / 'figures-zh' / f'{f}.{ext}').is_file(), f'{f}.{ext}')
        cap = (self.out / 'FIGURES-qkd4.zh-TW.md').read_text()
        self.assertIn('Registration Request → Registration Accept', cap)
        self.assertIn('計入的正式 run：24 個', cap)
        self.assertIn('PQC+QKD 660 ms', cap)                      # first-registration median from the tables
        self.assertNotIn('nan', cap)

    def test_endpoint_pdu(self):
        """--endpoint pdu measures Request -> PDU Session established (Accept + PDU_EXTRA_MS here)."""
        out = self.tmp / 'out-pdu'
        p = subprocess.run([sys.executable, str(SCRIPT), '--vmb', str(self.tmp / 'vmb'), '--vma', str(self.tmp / 'vma'),
                            '--plan', str(self.tmp / 'plan.json'), '--out', str(out), '--bootstrap', '200',
                            '--expect-runs', '25', '--endpoint', 'pdu'], capture_output=True, text=True)
        self.assertIn('"runs": 24', p.stdout, p.stderr[-3000:])
        with open(out / 'tables' / 'first_registration.csv') as f:
            first = {r['profile']: r for r in csv.DictReader(f)}
        self.assertAlmostEqual(float(first['pqc-qkd']['p50_ms']), 660.0 + PDU_EXTRA_MS, places=3)
        with open(out / 'tables' / 'latency_contrasts.csv') as f:
            rr = [r for r in csv.DictReader(f) if r['kind'] == 'rereg' and r['ues'] == '10'
                  and r['contrast'] == 'PQC - Classical']
        self.assertAlmostEqual(float(rr[0]['diff_mean_ms']), 1.0, places=3)      # constant offset cancels
        self.assertEqual(json.loads((out / 'inputs.json').read_text())['endpoint'], 'pdu')
        self.assertIn('Request → PDU Session established', (out / 'SUMMARY.md').read_text())
        z = subprocess.run([sys.executable, str(ROOT / 'scripts/analysis/report_zh.py'), '--qkd4', str(out)],
                           capture_output=True, text=True)
        self.assertEqual(z.returncode, 0, z.stderr[-3000:])
        self.assertIn('PDU Session 建立成功', (out / 'FIGURES-qkd4.zh-TW.md').read_text())


if __name__ == '__main__':
    unittest.main()
