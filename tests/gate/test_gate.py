import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[2] / 'scripts/vma_latency_gate.py'
spec = importlib.util.spec_from_file_location('gate', MODULE)
gate = importlib.util.module_from_spec(spec)
if MODULE.exists():
    spec.loader.exec_module(gate)

def capture_fixture(directory):
    (directory/'sbi.pcap').write_bytes(b'fixture')
    (directory/'sbi-bytes.csv').write_text('utc_bin,src_nf,dst_nf\n')
    return {'ready_utc':'2026-11-18T12:00:00Z','stop_requested_utc':'2026-11-18T13:10:00Z','statistics':{'kernel_drops':7,'interface_drops':None},'analysis':{'totals':{'tcp_payload_unknown_packets':0}}}

class ProtocolTests(unittest.TestCase):
    def test_valid_commands(self):
        self.assertEqual(gate.parse_command('prepare pqc sample-001'), ['prepare','pqc','sample-001'])
        self.assertEqual(gate.parse_command('status'), ['status'])
        self.assertEqual(len(gate.parse_command('post-check sample-001 2026-11-18T13:25:37.025Z 2026-11-18T13:26:41.973Z 600')),5)

    def test_reject_shell_and_extra_arguments(self):
        for text in ['', 'bash', 'status extra', 'status;id', '$(id)', 'prepare classical ../oops',
                     'prepare classical too', 'prepare CLASSICAL run-001', 'abort run-001\nstatus',
                     'post-check run-001 2026-11-18T10:00:00+00:00 2026-11-18T10:01:00Z 1',
                     'post-check run-001 2026-11-18T10:00:00Z 2026-11-18T09:00:00Z 1',
                     'post-check run-001 2026-11-18T10:00:00Z 2026-11-18T10:01:00Z １２',
                     'post-check run-001 2026-11-18T10:00:00Z 2026-11-18T10:01:00Z 10000000']:
            with self.subTest(text=text), self.assertRaises(gate.Invalid):gate.parse_command(text)

    def test_invalid_calendar_date(self):
        with self.assertRaises(gate.Invalid):gate.parse_utc('2026-02-30T00:00:00Z')

class EvidenceTests(unittest.TestCase):
    def test_lifecycle_multiplicity(self):
        a='UE SUPI[imsi-001011234567891] DNN[internet] IPv4[10.45.0.2]'
        b='Removed Session: UE IMSI:[imsi-001011234567891] DNN:[internet:1] IPv4:[10.45.0.2]'
        result=gate.session_summary('\n'.join([a,a,b]),2)
        self.assertEqual(result['established'],2)
        self.assertEqual(result['released'],1)
        self.assertEqual(result['paired'],1)
        self.assertFalse(result['match'])
        self.assertEqual(result['distinct_imsis'],1)
        self.assertTrue(gate.session_summary(a+'\n'+b,1)['match'])

    def test_unknown_counter_is_not_zero(self):
        r=gate.counters({'amf':'','smf':'','upf':''})
        self.assertIsNone(r['smf_sessions']);self.assertFalse(r['zero'])
        r=gate.counters({'amf':'Number of gNB-UEs is now 0\nNumber of AMF-Sessions is now 0',
                         'smf':'Number of SMF-Sessions is now 0','upf':'Number of UPF-sessions is now 0'})
        self.assertTrue(r['zero'])

    def test_tls_requires_real_success_and_expected_algorithms(self):
        classical='Protocol version: TLSv1.3\nSignature type: rsa_pss_rsae_sha256\nVerification: OK\nVerified peername: nrf.open5gs.org\nPeer Temp Key: X25519, 253 bits\n'
        self.assertTrue(gate.verify_tls(classical,'classical'))
        self.assertFalse(gate.verify_tls(classical,'pqc'))
        self.assertFalse(gate.verify_tls(classical.replace('Verification: OK','Verification: failed'),'classical'))
        pqc=classical.replace('rsa_pss_rsae_sha256','mldsa65').replace('Peer Temp Key: X25519, 253 bits','Negotiated TLS1.3 group: X25519MLKEM768')
        self.assertTrue(gate.verify_tls(pqc,'pqc'))

if __name__=='__main__':unittest.main()

class RuntimeTests(unittest.TestCase):
    def test_busy_is_reported_without_running_action(self):
        import fcntl
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); g=gate.Gate(p,p/'runtime',p/'evidence',p/'lock')
            with (p/'lock').open('w') as f:
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaises(gate.Busy):g.dispatch(['abort','run-001'])

    def test_timeout_kills_child_process_group(self):
        import os,sys,time
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'late'
            with self.assertRaises(gate.Deadline):
                gate.run_bounded([sys.executable,'-c',
                    'import subprocess,time,sys; subprocess.Popen([sys.executable,"-c",'+repr('import time;from pathlib import Path;time.sleep(.5);Path('+repr(str(p))+').touch()')+']); time.sleep(10)'],timeout=.05)
            time.sleep(.6)
            self.assertFalse(p.exists())

    def test_foreign_run_cannot_abort(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); g=gate.Gate(p,p/'runtime',p/'evidence',p/'lock')
            g.save({'run_id':'run-001','phase':'ready'})
            with self.assertRaises(gate.Invalid):g.require_run('run-002')

    def test_reused_run_refused_even_if_no_active_run(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);g=gate.Gate(p,p/'runtime',p/'evidence',p/'lock')
            (p/'runs').mkdir();(p/'runs'/'run-001.json').write_text('{}')
            with self.assertRaises(gate.Invalid):g.new_run('run-001','classical')

    def test_json_rejection_does_not_touch_runtime(self):
        out=io.StringIO()
        with contextlib.redirect_stdout(out):code=gate.main(['status;id'])
        self.assertEqual(code,2);self.assertFalse(json.loads(out.getvalue())['ok'])
        self.assertEqual(len(out.getvalue().splitlines()),1)

class RunBehaviorTests(unittest.TestCase):
    def test_post_check_reports_workload_mismatch_as_successful_audit(self):
        import datetime
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);monitor=p/'evidence'/'run-001'/'monitor';monitor.mkdir(parents=True)
            (monitor/'metadata.json').write_text(json.dumps({'end_utc':'2026-11-18T13:10:00Z','errors':0,'clock_jumps':[],'sbi_capture':capture_fixture(monitor)}))
            class FakeRuntime(gate.Gate):
                def ensure_original_core(self,s):pass
                def logs(self,directory,since=None,until=None):
                    return {'smf':'UE SUPI[imsi-001011234567891] DNN[internet] IPv4[10.45.0.2]\nNumber of SMF-Sessions is now 1',
                            'amf':'Number of gNB-UEs is now 1\nNumber of AMF-Sessions is now 1',
                            **{n:'' for n in gate.NAMES if n not in ('amf','smf')}}
                def stop_monitor(self,s):pass
            g=FakeRuntime(p/'state',p/'runtime',p/'evidence',p/'lock')
            g.save({'run_id':'run-001','phase':'ready','ready_utc':'2026-11-18T13:00:00Z',
                    'monitor':{'directory':str(monitor)},'monitoring':{'until_utc':'2026-11-18T13:30:00Z'}})
            result=g.dispatch(['post-check','run-001','2026-11-18T13:01:00Z','2026-11-18T13:02:00Z','2'])
            self.assertTrue(result['ok']);self.assertFalse(result['sessions']['match'])
            self.assertFalse(result['counters_after']['zero'])
            self.assertEqual(g.load()['phase'],'finished')

    def test_fresh_baseline_requires_complete_startup_marker_without_ue_activity(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);g=gate.Gate(p,p,p,p/'lock')
            self.assertFalse(g.check_zero({'amf':'','smf':'','upf':''},allow_fresh=True)['zero'])
            logs={'amf':'AMF initialize...done','smf':'SMF initialize...done','upf':'UPF initialize...done'}
            self.assertTrue(g.check_zero(logs,allow_fresh=True)['zero'])
            logs['smf']+='\nUE SUPI[imsi-001011234567891]'
            self.assertFalse(g.check_zero(logs,allow_fresh=True)['zero'])

    def test_real_trial_log_fixture(self):
        fixture=Path(__file__).resolve().parents[2]/'validation-results/nodelay-on-100ue-cleanup-20261118-212936/smf-window.log'
        if not fixture.exists():self.skipTest('Local validation fixture not distributed')
        r=gate.session_summary(fixture.read_text(),600)
        self.assertTrue(r['match']);self.assertEqual(r['distinct_imsis'],100)

class RecoveryTests(unittest.TestCase):
    def test_status_deadline_is_not_success(self):
        class Hung(gate.Gate):
            def inspect(self):raise gate.Deadline('Action timed out')
        with self.assertRaises(gate.Deadline):Hung().status()

    def test_abort_stops_monitor_and_finalizes_if_container_logs_unavailable(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);calls=[]
            class Partial(gate.Gate):
                def logs(self,*args,**kwargs):raise gate.Deadline('Missing AMF / Docker command timed out')
                def stop_monitor(self,s):calls.append('stopped')
            g=Partial(p/'state',p/'runtime',p/'evidence',p/'lock')
            (p/'evidence'/'run-001').mkdir(parents=True)
            g.save({'run_id':'run-001','phase':'failed'})
            r=g.dispatch(['abort','run-001'])
            self.assertEqual(calls,['stopped']);self.assertEqual(g.load()['phase'],'aborted')
            self.assertFalse(r['ok']);self.assertIn('Missing AMF',str(r['warnings']))

class ResponseIdentityTests(unittest.TestCase):
    def test_response_identity_for_all_four_commands(self):
        cases=[('status',None),('prepare classical trial-identity-001','trial-identity-001'),
               ('post-check trial-identity-001 2026-11-18T10:00:00Z 2026-11-18T10:01:00Z 60','trial-identity-001'),
               ('abort trial-identity-001','trial-identity-001')]
        for command,run_id in cases:
            with self.subTest(command=command):
                args=gate.parse_command(command)
                r=gate.response_for(args,{'ok':True})
                self.assertEqual(r['verb'],args[0])
                if run_id:self.assertEqual(r['run_id'],run_id)
                else:self.assertNotIn('run_id',r)
                failure=gate.response_for(args,{'ok':False,'error':'timeout'})
                self.assertEqual(failure['verb'],args[0])
                if run_id:self.assertEqual(failure['run_id'],run_id)

    def test_post_check_saved_and_returned_identity(self):
        # Exercise the real post-check method and saved JSON with an empty window.
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);monitor=p/'evidence'/'trial-identity-001'/'monitor';monitor.mkdir(parents=True)
            (monitor/'metadata.json').write_text(json.dumps({'end_utc':'2026-11-18T13:10:00Z','errors':0,'clock_jumps':[],'sbi_capture':capture_fixture(monitor)}))
            class LocalRuntime(gate.Gate):
                def ensure_original_core(self,s):pass
                def logs(self,*args,**kwargs):return {n:'' for n in gate.NAMES}
                def stop_monitor(self,s):pass
            g=LocalRuntime(p/'state',p/'runtime',p/'evidence',p/'lock')
            g.save({'run_id':'trial-identity-001','phase':'ready','ready_utc':'2026-11-18T13:00:00Z',
                    'monitor':{'directory':str(monitor)},'monitoring':{'until_utc':'2026-11-18T13:30:00Z'}})
            r=g.post_check('trial-identity-001','2026-11-18T13:01:00Z','2026-11-18T13:02:00Z','0')
            self.assertEqual(r['verb'],'post-check');self.assertEqual(r['run_id'],'trial-identity-001')
            saved=json.loads((monitor.parent/'post-check-response.json').read_text())
            self.assertEqual(saved['verb'],r['verb']);self.assertEqual(saved['run_id'],r['run_id'])

class SbiGateTests(unittest.TestCase):
    def test_kernel_drops_warn_but_do_not_fail_audit(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);(p/'sbi-bytes.csv').write_text('utc_bin,src_nf,dst_nf\n');(p/'sbi.pcap').write_bytes(b'pcap')
            fields,warnings=gate.capture_fields(p,{'sbi_capture':{'statistics':{'kernel_drops':7,'interface_drops':None},'analysis':{'totals':{'tcp_payload_unknown_packets':0}}}})
            self.assertEqual(fields['capture_drops'],7);self.assertTrue(warnings)
            self.assertEqual(Path(fields['sbi_bytes_file']),p/'sbi-bytes.csv')

    def test_missing_capture_stats_is_not_silently_zero(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(gate.Failure):gate.capture_fields(Path(d),{})

class GracefulCaptureBoundaryTests(unittest.TestCase):
    def test_monitor_stop_preserves_capture_until_collector_end(self):
        import os,signal,subprocess,sys,time
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);meta=p/'metadata.json'
            script='''import json,os,signal,subprocess,sys,time
from pathlib import Path
p=Path(sys.argv[1]);child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'])
def publish(value):
 t=p.with_suffix('.tmp');t.write_text(json.dumps(value));t.replace(p)
def done(*_):
 time.sleep(.1)
 alive=child.poll() is None
 if alive:child.terminate()
 child.wait()
 publish({'end_utc':'2026-11-19T00:00:01Z','capture_alive_at_end':alive})
 sys.exit(0)
signal.signal(signal.SIGTERM,done)
publish({'collector_pid':os.getpid(),'collector_start_token':Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]})
while True:time.sleep(.1)
'''
            proc=subprocess.Popen([sys.executable,'-c',script,str(meta)],start_new_session=True)
            try:
                for _ in range(100):
                    if meta.exists():break
                    time.sleep(.01)
                g=gate.Gate(p,p,p,p/'lock')
                g.stop_monitor({'monitor':{'directory':str(p),'pid':proc.pid,
                    'start_token':gate.process_token(proc.pid),'boot_id':gate.boot_id()}})
                proc.wait(timeout=2)
                self.assertTrue(json.loads(meta.read_text())['capture_alive_at_end'])
            finally:
                if proc.poll() is None:os.killpg(proc.pid,signal.SIGKILL);proc.wait()

class TlsProbeStreamsTests(unittest.TestCase):
    def test_production_probe_keeps_binary_application_data_out_of_diagnostics(self):
        import os,subprocess
        text=(MODULE.parent/'restart-classical-core.sh').read_text()
        start=text.index('if timeout 10s docker run')+len('if ')
        end=text.index('; then ready=yes; break; fi',start)
        command=text[start:end]
        diagnostics=('Connecting to 10.33.33.3\nCONNECTION ESTABLISHED\nProtocol version: TLSv1.3\n'
            'Ciphersuite: TLS_AES_256_GCM_SHA384\nSignature type: rsa_pss_rsae_sha256\n'
            'Verification: OK\nVerified peername: nrf.open5gs.org\nPeer Temp Key: X25519, 253 bits\nDONE\n')
        settings=bytes.fromhex('000006040000000000000300004000')
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);fake=p/'docker'
            prefix,suffix=diagnostics.split('Verification:',1)
            self.assertFalse(gate.verify_tls(prefix+settings.decode('latin1')+'Verification:'+suffix,'classical'))
            fake.write_text('#!/usr/bin/python3\nimport os\nos.write(2,'+repr(prefix.encode())+')\nos.write(1,'+repr(settings)+')\nos.write(2,'+repr(('Verification:'+suffix).encode())+')\n')
            fake.chmod(0o755)
            env={**os.environ,'PATH':str(p)+':'+os.environ.get('PATH','/usr/bin:/bin'),
                 'REPORT_DIR':str(p),'CERT_DIR':str(p),'TLS_GROUP':'X25519','TLS_SIGNATURE':'rsa_pss_rsae_sha256'}
            subprocess.run(['/bin/bash','-c',command],env=env,check=True)
            self.assertEqual((p/'nrf-handshake.txt').read_text(),diagnostics)
            self.assertEqual((p/'nrf-application.bin').read_bytes(),settings)
            self.assertTrue(gate.verify_tls((p/'nrf-handshake.txt').read_text(),'classical'))

    def test_wrong_algorithms_are_still_rejected(self):
        wrong='Protocol version: TLSv1.3\nSignature type: mldsa65\nVerification: OK\nVerified peername: nrf.open5gs.org\nNegotiated TLS1.3 group: X25519MLKEM768\n'
        self.assertFalse(gate.verify_tls(wrong,'classical'))
