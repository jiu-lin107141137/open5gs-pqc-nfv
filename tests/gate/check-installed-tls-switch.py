#!/usr/bin/python3 -I
"""Administrator-only idle-core test: actual PQC then classical, no UE workload."""
import datetime
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import time

ROOT=Path(__file__).resolve().parents[2]

def main():
    if os.geteuid()!=0:raise SystemExit('Run locally with sudo')
    spec=importlib.util.spec_from_file_location('gate',ROOT/'scripts/vma_latency_gate.py')
    gate=importlib.util.module_from_spec(spec);spec.loader.exec_module(gate)
    suffix=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')
    report=Path('/var/log/vma-latency-gate')/('tls-switch-selftest-'+suffix+'.json')
    records=[]
    def invoke(command):
        print('START '+command,flush=True);start=time.monotonic()
        p=subprocess.run(['/usr/sbin/runuser','-u','vma-gate','--','/usr/bin/env',
                          'SSH_ORIGINAL_COMMAND='+command,'/usr/local/bin/vma-latency-gate'],
                         capture_output=True,text=True,timeout=320)
        result=json.loads(p.stdout)
        records.append({'command':command,'elapsed_s':round(time.monotonic()-start,3),'exit':p.returncode,'response':result})
        report.write_text(json.dumps(records,indent=2)+'\n');report.chmod(0o644)
        assert p.returncode==0 and result['ok'],records[-1]
        print('OK '+json.dumps({'verb':result['verb'],'profile':result.get('profile'),
                              'elapsed_s':records[-1]['elapsed_s']}),flush=True)
        return result
    status=invoke('status')
    assert status['gate_version']=='1.1.1' and not status['maintenance'] and not status['busy']
    for profile in ('pqc','classical'):
        rid='local-tls-switch-'+profile+'-'+suffix
        result=invoke('prepare '+profile+' '+rid)
        assert result['profile_verified'] and result['baseline']['zero'],result
        evidence=Path(result['evidence_dir']);raw=(evidence/'tls-evidence.txt').read_text()
        assert not any(ord(c)<32 and c not in '\n\r\t' for c in raw),'Binary output still in diagnostics'
        assert gate.verify_tls(raw,profile),raw
        assert (evidence/'tls-probe-application.bin').exists(),'Missing separately preserved application stream'
        records[-1]['tls_diagnostic_text']=raw
        records[-1]['application_stdout_bytes']=(evidence/'tls-probe-application.bin').stat().st_size
        invoke('abort '+rid)
    invoke('status')
    print('TLS_SWITCH_SELFTEST_PASSED '+str(report),flush=True)

if __name__=='__main__':main()
