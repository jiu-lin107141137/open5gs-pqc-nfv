import importlib.util
import sys
from pathlib import Path
import fcntl
import subprocess
import unittest
import tempfile
from unittest.mock import patch
from contextlib import contextmanager

class _Assertions:
    raises = staticmethod(unittest.TestCase().assertRaises)
pytest = _Assertions()

P = Path(__file__).resolve().parents[2] / 'scripts/gate12_evidence.py'
spec = importlib.util.spec_from_file_location('gate12_evidence', P)
e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e)
A='2026-11-26T00:00:00Z'
B='2026-11-26T00:01:00Z'
H='[SBI-TLS] Handshake completed: TLS=TLSv1.3, Group=X25519-MLKEM768, Cipher=TLS_AES_256_GCM_SHA384, PSK=yes, Peer=amf, KEX=psk_dhe_ke'

def test_rejects_commands():
    for command in ['logs db '+A+' '+B,'logs ../x '+A+' '+B,'logs amf;id '+A+' '+B,'logs /tmp/x '+A+' '+B,'logs amf 2026-02-30T00:00:00Z '+B,'logs amf '+B+' '+A,'logs amf '+A+' 2026-11-26T01:00:01Z','status\n','prepare qkd bad','logs amf 2026-11-26T00:00:00.123456789Z '+B]:
        with pytest.raises(e.Invalid): e.parse_command(command)

def test_profiles_and_times():
    for p in ('classical','pqc','qkd','pqc-qkd'):
        assert e.parse_command('prepare '+p+' run-123') == ['prepare',p,'run-123']
    assert e.parse_utc(A).utcoffset().total_seconds()==0
    assert e.parse_command('logs qkdn-node-i '+A+' '+B)[1]=='qkdn-node-i'

def test_handshake_evidence_and_exact_counters():
    parsed=e.validate_handshake(H,'pqc-qkd')
    assert parsed['peer']=='amf' and 'signature' not in parsed
    with pytest.raises(e.Failure): e.validate_handshake(H,'qkd')
    logs={'amf':'2026-11-26T00:00:00.123456789Z '+H+'\nSBI TLS handshake failed\n[QKDN-PSK] SBI client connection key identity fingerprint=abc\n[QKDN-PSK] SBI client prefetched key identity fingerprint=def\nQKDN key request failed\nNo prefetched QKD key\nCertificate handshake refused for QKD SBI peer'}
    assert e.summarize_handshakes(logs)==dict(total=1,by_kex={'psk_dhe_ke':1},psk_yes=1,psk_no=0,other_cipher=0,failed=1,by_nf={'amf':1})
    q=e.summarize_qkd(logs,{'a':12},{'a':11})
    assert [q[k] for k in ('keys_consumed','prefetched','key_request_failures','no_prefetched_key','certificate_refused','fallback_handshakes')]==[1,1,1,1,1,0]
    assert q['kme_pool_after']=={'a':11}

def test_gate_logs_redact_pem_body_and_keys_and_filter():
    tmp_path=Path(tempfile.mkdtemp())
    gate=tmp_path/'audit'; lock=tmp_path/'lock'
    gate.write_text('\n'.join(A+' '+s for s in ['safe fingerprint=abc key_ID=def','-----BEGIN PRIVATE KEY-----','hiddenbody','-----END PRIVATE KEY-----','CLIENT_RANDOM secret','key='+('ab'*32),'key="'+('YWJj'*12)+'"'])+'\n'+B+' excluded\n')
    r=e.LogReader(gate,lock).read('gate',A,B)
    assert r['line_count']==7 and r['redacted']==6
    assert r['lines'][0].endswith('safe fingerprint=abc key_ID=def')
    assert all(s=='[redacted]' for s in r['lines'][1:])
    with lock.open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(e.Busy):e.LogReader(gate,lock).read('gate',A,B)

def test_docker_fixed_argv_and_oldest_truncation():
    tmp_path=Path(tempfile.mkdtemp())
    original=subprocess.Popen
    seen=[]
    def spawn(argv,**kw):
        seen.append(argv)
        return original([sys.executable,'-c',"print('2026-11-26T00:00:00.123456789Z oldest');print('next\\n'*6000)"],**kw)
    with patch.object(e.subprocess,'Popen',spawn):
        r=e.LogReader(tmp_path/'audit',tmp_path/'lock').read('qkdn-node-a',A,B)
    assert seen[0]==['docker','logs','--timestamps','--since',A,'--until',B,'qkd-perf-qkdn-node-a-1']
    assert r['truncated'] and r['line_count']==5000 and 'oldest' in r['lines'][0]

def test_multiline_gate_secret_continues_into_window():
    tmp=Path(tempfile.mkdtemp())
    (tmp/'audit').write_text('2026-11-25T23:59:59Z -----BEGIN PRIVATE KEY-----\n'+A+' secretbody\n'+A+' -----END PRIVATE KEY-----\n')
    r=e.LogReader(tmp/'audit',tmp/'lock').read('gate',A,B)
    assert r['lines']==['[redacted]','[redacted]']

def test_byte_limit_and_malformed_evidence():
    tmp=Path(tempfile.mkdtemp())
    (tmp/'audit').write_text(A+' oldest\n'+A+' '+('x'*(2*1024*1024))+'\n')
    r=e.LogReader(tmp/'audit',tmp/'lock').read('gate',A,B)
    assert r['truncated'] and r['line_count']==1
    with pytest.raises(e.Failure): e.parse_handshake('[SBI-TLS] Handshake completed: TLS=TLSv1.3')

def load_tests(loader, tests, pattern):
    return unittest.TestSuite(unittest.FunctionTestCase(v) for k,v in list(globals().items()) if k.startswith('test_'))

if __name__ == '__main__':
    result=unittest.TextTestRunner(verbosity=2).run(load_tests(None,None,None))
    sys.exit(not result.wasSuccessful())

def test_docker_secret_body_without_pem_begin_in_window():
    tmp=Path(tempfile.mkdtemp())
    class Reader(e.LogReader):
        def _chunks(self,*args):
            yield (A+' '+('YWJj'*16)+'\n'+A+' "'+('ab'*32)+'",\n'+A+' fingerprint='+('ab'*32)+' key_ID=abc\n').encode()
    result=Reader(tmp/'audit',tmp/'lock').read('amf',A,B)
    assert result['lines'][:2]==['[redacted]','[redacted]']
    assert 'fingerprint=' in result['lines'][2] and result['redacted']==2

def test_qkd_counts_http_errors_as_key_request_failures():
    logs={'nrf':'QKDN key request returned HTTP 400\nQKDN key request returned HTTP 503\nQKDN key request failed: timeout\nQKDN key API returned an invalid key response\n[QKDN-PSK] QKDN key prefetch failed for peer\n'}
    assert e.summarize_qkd(logs)['key_request_failures']==4

def test_qkd_http_failures_keep_server_and_client_events():
    logs={'nrf':'QKDN key request returned HTTP 400\n'*7,'amf':'QKDN key request returned HTTP 400\n'*3}
    assert e.summarize_qkd(logs)['key_request_failures']==10

def test_expiry_and_kme_audit_window_counts():
    logs={'nrf':'[QKDN-PSK] SBI client prefetched key identity fingerprint=abc expiry=kme\n[QKDN-PSK] SBI client prefetched key identity fingerprint=def expiry=assumed\n[QKDN-PSK] SBI client discarded expiring prefetched key fingerprint=abc'}
    audit={'a':'2026-11-26T00:00:10.123456789Z {"event":"etsi014","operation":"dec_keys","status":400,"reason":"expired"}\n2026-11-25T23:59:59Z {"event":"etsi014","operation":"dec_keys","status":400,"reason":"expired"}\n2026-11-26T00:00:20Z {"event":"etsi014","operation":"enc_keys","status":200,"reason":"ok"}\n2026-11-26T00:00:30Z {"event":"health","status":400}'}
    r=e.summarize_qkd(logs,kme_logs=audit,since=A,until=B)
    assert r['keys_discarded']==1
    assert r['expiry_source']=={'kme':1,'assumed':1}
    assert r['kme_failures_by_reason']=={'dec_keys/expired':1}
