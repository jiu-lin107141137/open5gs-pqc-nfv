#!/usr/bin/env python3
"""Administrator-only, no UE load: verify actual installed response identities."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import time


def utc():return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')

def main():
    if os.geteuid()!=0:raise SystemExit('Run locally with sudo; requires idle core and no remote workload')
    output=[]
    suffix=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')
    report=Path('/var/log/vma-latency-gate')/('protocol-identity-selftest-'+suffix+'.json')
    def invoke(command):
        start=time.monotonic();print('CHECK_START '+command,flush=True)
        p=subprocess.run(['/usr/sbin/runuser','-u','vma-gate','--','/usr/bin/env',
                          'SSH_ORIGINAL_COMMAND='+command,'/usr/local/bin/vma-latency-gate'],
                         capture_output=True,text=True,timeout=320)
        r=json.loads(p.stdout);args=command.split()
        assert p.returncode==0 and r['ok'],(command,p.returncode,r)
        assert r['verb']==args[0],r
        if args[0]!='status':assert r['run_id']==(args[2] if args[0]=='prepare' else args[1]),r
        output.append({'command':command,'elapsed_s':round(time.monotonic()-start,3),'response':r})
        report.write_text(json.dumps(output,indent=2)+'\n');report.chmod(0o644)
        print('CHECK_OK '+json.dumps({'verb':r['verb'],'run_id':r.get('run_id'),'elapsed_s':output[-1]['elapsed_s']}),flush=True)
        return r
    s=invoke('status');assert not s['maintenance'] and not s['busy'] and s['core_up']
    assert tuple(map(int,s['gate_version'].split('.')[:2]))>=(1,1) and s['gate_version'].split('.')[0]=='1',s
    first='local-identity-post-'+suffix
    p=invoke('prepare classical '+first);assert p['profile_verified'] and p['baseline']['zero']
    begin=utc();time.sleep(2);end=utc()
    c=invoke('post-check '+first+' '+begin+' '+end+' 0')
    assert c['sessions']['match'] and c['distinct_imsis']==0,c
    assert isinstance(c['capture_drops'],int) and c['capture_drops']==0,c
    assert Path(c['sbi_bytes_file']).is_file() and Path(c['sbi_pcap_file']).is_file(),c
    second='local-identity-abort-'+suffix
    p=invoke('prepare classical '+second);assert p['profile_verified'] and p['baseline']['zero']
    invoke('abort '+second)
    invoke('status')
    print('INSTALLED_PROTOCOL_IDENTITY_CHECKS_PASSED '+str(report),flush=True)

if __name__=='__main__':main()
