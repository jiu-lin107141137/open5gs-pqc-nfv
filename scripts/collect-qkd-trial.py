#!/usr/bin/env python3
"""Read-only gate 1.2 collector; actual timestamps, target cadence one second.

km-bytes.csv has UTC one-second bins clipped to [start,end), nf and kme
logical labels, direction nf_to_kme or kme_to_nf, packets, IPv4 total bytes,
and TCP payload bytes including retransmissions. Zero bins are explicit for
all NF/KME directed pairs. Fragment payload is blank/unknown, retransmissions
are blank/not classified; bin_coverage_s records partial boundary bins.
Raw KM pcap is km-capture/sbi.pcap. Never add TX and RX as network totals.
"""
import argparse
import concurrent.futures
import csv
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import signal
import subprocess
import time

_spec=importlib.util.spec_from_file_location('legacy_collector',Path(__file__).with_name('collect-vma-trial.py'))
LEGACY=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(LEGACY)
SBI_CAPTURE=LEGACY.SBI_CAPTURE
CORE_CONTAINERS={n:'qkd-perf-'+n for n in LEGACY.NAMES}
QKDN_CONTAINERS={'qkdn-manager':'qkd-perf-qkdn-manager-1',**{'qkdn-node-'+n:'qkd-perf-qkdn-node-'+n+'-1' for n in 'abcdefghi'}}
SBI_NETWORK='qkd-perf-sbi'
KM_NETWORK='qkd-perf-qkdn_qkdn'
COLUMNS=['sample','utc','monotonic_s','schedule_lateness_ms','entity','cpu_percent','memory_raw_bytes','memory_working_set_bytes','memory_limit_bytes','load1','status']
STOP=False

def network_mappings(state):
    indexed={x['Name'].lstrip('/'):x for x in state}
    def mapping(containers,network):
        result={n:str(ipaddress.IPv4Address(indexed[c]['NetworkSettings']['Networks'][network]['IPAddress'])) for n,c in containers.items()}
        if len(set(result.values()))!=len(result):raise ValueError('Duplicate network addresses')
        return result
    sbi_containers={n:CORE_CONTAINERS[n] for n in SBI_CAPTURE.SBI_NAMES}
    sbi=mapping(sbi_containers,SBI_NETWORK)
    nf=mapping(sbi_containers,KM_NETWORK)
    kme=mapping({n:c for n,c in QKDN_CONTAINERS.items() if n!='qkdn-manager'},KM_NETWORK)
    if set(nf.values()) & set(kme.values()):raise ValueError('NF/KME addresses overlap')
    return sbi,nf,kme

def bridge_interface(network):
    if network.get('Driver','bridge')!='bridge':raise ValueError('KM network must use bridge driver')
    return network.get('Options',{}).get('com.docker.network.bridge.name') or 'br-'+network['Id'][:12]

def km_filter(nf,kme):
    def hosts(prefix,mapping):return '('+' or '.join(prefix+' host '+str(ipaddress.IPv4Address(v)) for v in sorted(mapping.values()))+')'
    if not nf or not kme or set(nf.values()) & set(kme.values()):raise ValueError('Expected disjoint nonempty NF and KME sets')
    return 'ip and tcp and (('+hosts('src',nf)+' and '+hosts('dst',kme)+') or ('+hosts('src',kme)+' and '+hosts('dst',nf)+'))'

def export_km(source,destination,nf,kme):
    with Path(source).open() as src,Path(destination).open('w') as dst:
        rows=csv.DictReader(src)
        fields=['utc_bin','nf','kme','direction']+[n for n in rows.fieldnames if n not in ('utc_bin','src_nf','dst_nf')]
        writer=csv.DictWriter(dst,fieldnames=fields);writer.writeheader()
        for row in rows:
            a,b=row.pop('src_nf'),row.pop('dst_nf')
            if a in nf and b in kme:row.update(nf=a,kme=b,direction='nf_to_kme')
            elif a in kme and b in nf:row.update(nf=b,kme=a,direction='kme_to_nf')
            else:continue
            writer.writerow(row)

def stop_captures(captures,metadata):
    for key,capture in captures.items():
        capture.info['capture_was_ready']=bool(capture.info.get('ready_utc') or capture.info.get('capture_ready'))
        try:capture.stop()
        except Exception as exc:
            metadata['errors']+=1;capture.info['failure']=str(exc)
        capture.info['capture_ready']=False
        metadata[key]=capture.info

def sample_resources(out,metadata,begin,duration,captures):
    previous={};previous_host=None;index=0;base_offset=time.time()-time.monotonic()
    with (out/'resources.csv').open('w') as core,(out/'qkdn-resources.csv').open('w') as qkdn,(out/'errors.log').open('a') as errors,concurrent.futures.ThreadPoolExecutor(max_workers=21) as pool:
        writers=[csv.writer(core),csv.writer(qkdn)]
        for w in writers:w.writerow(COLUMNS)
        while not STOP and time.monotonic()-begin<duration:
            target=begin+index;delay=target-time.monotonic()
            if delay>0:time.sleep(min(delay,max(0,begin+duration-time.monotonic())))
            if STOP or time.monotonic()-begin>=duration:break
            now=time.monotonic();stamp=LEGACY.utc();late=max(0,now-target)*1000
            offset=time.time()-now
            if abs(offset-base_offset)>.5:metadata['clock_jumps'].append({'utc':stamp,'offset_change_s':offset-base_offset});base_offset=offset
            def row(writer,entity,values):writer.writerow([index,LEGACY.utc(),time.monotonic(),late,entity,*values])
            def failure(writer,entity,exc):
                metadata['errors']+=1;errors.write(f'{LEGACY.utc()} {entity}: {exc}\n');errors.flush()
                row(writer,entity,['','','','','','error'])
            try:
                values,mem=LEGACY.host();cpu=None
                if previous_host:
                    delta=sum(values)-sum(previous_host);idle=values[3]+values[4]-previous_host[3]-previous_host[4]
                    if delta>0:cpu=100*(delta-idle)/delta
                previous_host=values
                row(writers[0],'host',[cpu,mem['MemTotal']-mem['MemAvailable'],'',mem['MemTotal'],os.getloadavg()[0],'ok'])
            except Exception as exc:failure(writers[0],'host',exc)
            futures=[(writer,name,pool.submit(LEGACY.stats,container)) for writer,containers in zip(writers,(CORE_CONTAINERS,QKDN_CONTAINERS)) for name,container in containers.items()]
            for writer,name,future in futures:
                try:
                    s=future.result();current=s['cpu_stats'];cpu=LEGACY.cpu_percent(current,previous.get(name));previous[name]=current
                    raw,working=LEGACY.memory_usage(s.get('memory_stats',{}))
                    row(writer,name,[cpu,raw,working,s.get('memory_stats',{}).get('limit',''),'','ok'])
                except Exception as exc:failure(writer,name,exc)
            for key,name in [('sbi_capture','tcpdump'),('km_capture','tcpdump-km')]:
                try:
                    cpu,rss=captures[key].usage();row(writers[0],name,[cpu,rss,'','','','ok'])
                except Exception as exc:
                    captures[key].info['capture_ready']=False
                    captures[key].info['failure']=str(exc);failure(writers[0],name,exc)
            core.flush();qkdn.flush()
            metadata.update({key:c.info for key,c in captures.items()})
            LEGACY.save_metadata(out/'metadata.json',metadata)
            index=max(index+1,int(time.monotonic()-begin))

def collect(args):
    global STOP
    STOP=False
    out=args.output_dir;out.mkdir(parents=True)
    metadata={'gate_version':'1.2.0','profile':args.profile,'startup_utc':LEGACY.utc(),'start_utc':None,'duration_limit_s':args.duration,
              'collector_pid':os.getpid(),'collector_start_token':Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19],
              'cadence_target_s':1,'errors':0,'clock_jumps':[],
              'cpu_percent_definition':'container 100%=one logical CPU; host 100%=all CPUs',
              'memory_definition':'raw cgroup usage plus working-set estimate excluding inactive_file; not RSS',
              'tcpdump_resource_definition':'entity tcpdump and tcpdump-km: CPU 100%=one logical CPU; memory_raw_bytes=process RSS; other memory columns empty',
              'qkdn_resource_definition':'QKDN manager and nine KME nodes; excluded from core NF CPU aggregate',
              'qkdn_resources_file':str(out/'qkdn-resources.csv'),'km_traffic_file':str(out/'km-bytes.csv')}
    captures={};begin=time.monotonic()
    def stop(sig,frame):
        global STOP
        STOP=True
    for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,stop)
    try:
        state=json.loads(subprocess.check_output(['docker','inspect',*CORE_CONTAINERS.values(),*QKDN_CONTAINERS.values()],text=True,timeout=15))
        if not all(x['State']['Running'] for x in state):raise ValueError('Expected all core and QKDN containers running')
        selected={c for n,c in CORE_CONTAINERS.items() if n in SBI_CAPTURE.SBI_NAMES}
        profiles=[{e.split('=',1)[1] for e in x['Config'].get('Env',[]) if e.startswith('OGS_TLS_PROFILE=')} for x in state if x['Name'].lstrip('/') in selected]
        if len(profiles)!=9 or any(p!={args.profile} for p in profiles):raise ValueError('Runtime does not match requested monitoring profile')
        sbi,nf,kme=network_mappings(state)
        network=json.loads(subprocess.check_output(['docker','network','inspect',KM_NETWORK],text=True,timeout=15))[0]
        metadata.update(nf_ip_map=sbi,kme_nf_ip_map=nf,kme_ip_map=kme,images={x['Name']:x['Image'] for x in state})
        metadata['provenance']={'deployment':'qkd-perf','network':KM_NETWORK,'network_id':network['Id']}
        captures['sbi_capture']=SBI_CAPTURE.Capture(out,sbi,'br-qkd-perf')
        kmout=out/'km-capture';kmout.mkdir()
        captures['km_capture']=SBI_CAPTURE.Capture(kmout,{**nf,**kme},bridge_interface(network))
        captures['km_capture'].info['bpf_filter']=km_filter(nf,kme)
        for key,capture in captures.items():
            if STOP:raise RuntimeError('Interrupted during capture startup')
            capture.start();capture.info['capture_was_ready']=True
        metadata['start_utc']=LEGACY.utc();begin=time.monotonic()
        metadata.update({key:c.info for key,c in captures.items()})
        LEGACY.save_metadata(out/'metadata.json',metadata)
        print('COLLECTOR_READY',metadata['start_utc'],'output='+str(out),flush=True)
        sample_resources(out,metadata,begin,args.duration,captures)
    except Exception as exc:
        metadata['errors']+=1;metadata['failure']=str(exc)
        (out/'sampling-failure.txt').write_text(str(exc)+'\n')
    finally:
        end=LEGACY.utc();stop_captures(captures,metadata)
        for key,capture in captures.items():
            try:
                summary=SBI_CAPTURE.aggregate(capture.out/'sbi.pcap',capture.mapping,SBI_CAPTURE.time_ns(metadata['start_utc']),SBI_CAPTURE.time_ns(end),capture.out)
                summary['bpf_filter']=capture.info['bpf_filter']
                (capture.out/'sbi-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
                capture.info['analysis']=summary
                if key=='km_capture':export_km(capture.out/'sbi-bytes.csv',out/'km-bytes.csv',nf,kme)
            except Exception as exc:metadata['errors']+=1;capture.info['analysis_failure']=str(exc)
        metadata.update(end_utc=end,elapsed_s=time.monotonic()-begin)
        LEGACY.save_metadata(out/'metadata.json',metadata)
    print('COLLECTION_SAVED',out,'errors='+str(metadata['errors']),flush=True)
    return 1 if metadata['errors'] else 0

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration',type=int,default=600)
    parser.add_argument('--profile',choices=('classical','pqc','qkd','pqc-qkd'),default='classical')
    parser.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args()
    if args.duration<=0:parser.error('duration must be positive')
    if os.geteuid()!=0:parser.error('Run with sudo; requires Docker socket access')
    return collect(args)

if __name__=='__main__':raise SystemExit(main())
