#!/usr/bin/python3 -I
"""Administrator-only idle-core probe: no UE, no gNB, no core recreation."""
import csv
from decimal import Decimal
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]

def main():
    if os.geteuid()!=0:raise SystemExit('Run locally with sudo')
    with Path('/var/lib/vma-latency-gate/action.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=json.loads(Path('/var/lib/vma-latency-gate/active.json').read_text())
        assert state['phase'] in ('finished','aborted'),'A gate run is still active'
        items=json.loads(subprocess.check_output(['docker','inspect','nrf','amf'],text=True,timeout=10))
        profile=next(x.split('=',1)[1] for x in items[0]['Config']['Env'] if x.startswith('OGS_TLS_PROFILE='))
        output=Path('/var/log/vma-latency-gate')/('local-sbi-capture-'+time.strftime('%Y%m%d-%H%M%S'))
        output.mkdir(mode=0o700)
        dest=output/'monitor'
        with (output/'console.log').open('w') as console:
            p=subprocess.Popen(['/usr/bin/python3','-I',str(ROOT/'scripts/collect-vma-trial.py'),
                               '--profile',profile,'--duration','20','--output-dir',str(dest)],
                               stdout=console,stderr=subprocess.STDOUT,start_new_session=True)
        try:
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError((output/'console.log').read_text())
                if (dest/'metadata.json').exists() and (dest/'resources.csv').exists():
                    with (dest/'resources.csv').open() as f:rows=list(csv.DictReader(f))
                    if len(rows)>=13:break
                time.sleep(.1)
            else:raise RuntimeError('Collector did not become ready')
            group='X25519' if profile=='classical' else 'X25519MLKEM768'
            cmd=['docker','exec','-e','OPENSSL_CONF=/etc/ssl/openssl.cnf','amf',
                 '/opt/openssl-pqc/bin/openssl','s_client','-connect','nrf.open5gs.org:443',
                 '-servername','nrf.open5gs.org','-CAfile','/etc/open5gs/tls/ca.crt',
                 '-verify_hostname','nrf.open5gs.org','-verify_return_error','-tls1_3','-groups',group,'-brief']
            with (output/'probe-tls.log').open('w') as f:
                subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,check=True,timeout=10)
            time.sleep(2)
            os.kill(p.pid,signal.SIGTERM) # Graceful collector only; tcpdump must remain alive until its own stop.
            p.wait(timeout=40)
            assert p.returncode==0,(output/'console.log').read_text()
        finally:
            if p.poll() is None:os.killpg(p.pid,signal.SIGKILL);p.wait()
        metadata=json.loads((dest/'metadata.json').read_text());summary=json.loads((dest/'sbi-summary.json').read_text())
        assert metadata['errors']==0,metadata
        assert metadata['sbi_capture']['statistics']['kernel_drops']==0,metadata
        assert summary['totals']['packets']>0,'Bridge observation missed known NF-to-NF probe'
        rows=summary['nf_totals']
        assert next(x for x in rows if x['nf']=='amf')['tx_packets']>0,rows
        # Independent tshark IP/TCP length comparison over precisely the same monitor interval.
        args=['/usr/bin/tshark','-r',str(dest/'sbi.pcap'),'-T','fields',
              '-e','frame.time_epoch','-e','ip.src','-e','ip.dst','-e','ip.len','-e','tcp.len']
        text=subprocess.check_output(args,text=True,stderr=subprocess.DEVNULL,timeout=15)
        start=Decimal(str(__import__('datetime').datetime.fromisoformat(metadata['start_utc']).timestamp()))
        end=Decimal(str(__import__('datetime').datetime.fromisoformat(metadata['end_utc']).timestamp()))
        ips=set(metadata['nf_ip_map'].values());independent={'packets':0,'ip_bytes':0,'tcp_payload_bytes':0}
        for line in text.splitlines():
            fields=line.split('\t')
            if len(fields)!=5:continue
            stamp,src,dst,iplen,tcplen=fields
            if src in ips and dst in ips and src!=dst and start<=Decimal(stamp)<end:
                independent['packets']+=1;independent['ip_bytes']+=int(iplen);independent['tcp_payload_bytes']+=int(tcplen)
        assert all(summary['totals'][k]==v for k,v in independent.items()),(summary['totals'],independent)
        result={'ok':True,'profile':profile,'evidence_dir':str(output),'independent_tshark_totals':independent,
                'capture_stats':metadata['sbi_capture']['statistics'],
                'pcap_bytes':(dest/'sbi.pcap').stat().st_size,'csv_bytes':(dest/'sbi-bytes.csv').stat().st_size}
        (output/'result.json').write_text(json.dumps(result,indent=2)+'\n')
        print(json.dumps(result,indent=2))

if __name__=='__main__':main()
