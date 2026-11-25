#!/usr/bin/env python3
"""Read-only resource/log collection. Target cadence 1s; actual timestamps retained."""
import argparse
import concurrent.futures
import csv
import datetime
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import time

_spec=importlib.util.spec_from_file_location('sbi_capture',Path(__file__).with_name('sbi_capture.py'))
SBI_CAPTURE=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(SBI_CAPTURE)

NAMES = 'nrf amf smf ausf udm udr pcf nssf bsf upf db'.split()
STOP = False

class DockerHTTP(http.client.HTTPConnection):
    def __init__(self):
        super().__init__('localhost', timeout=2)
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect('/var/run/docker.sock')

def stats(name):
    c = DockerHTTP()
    try:
        c.request('GET', f'/containers/{name}/stats?stream=false&one-shot=true')
        r = c.getresponse()
        payload = r.read()
        if r.status != 200:
            raise RuntimeError(f'HTTP {r.status}: {payload[:100]!r}')
        return json.loads(payload)
    finally:
        c.close()

def cpu_percent(current, previous):
    if not previous:
        return None
    d = current['cpu_usage']['total_usage'] - previous['cpu_usage']['total_usage']
    system = current.get('system_cpu_usage', 0) - previous.get('system_cpu_usage', 0)
    cpus = current.get('online_cpus') or len(current['cpu_usage'].get('percpu_usage', []))
    return 100.0 * d / system * cpus if d >= 0 and system > 0 and cpus else None

def memory_usage(mem):
    raw = mem.get('usage', 0)
    cache = mem.get('stats', {}).get('inactive_file', mem.get('stats', {}).get('total_inactive_file', 0))
    return raw, max(0, raw-cache)

def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def save_metadata(path, data):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,indent=2))
    tmp.replace(path)

def host():
    values = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
    mem = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        k, v = line.split(':', 1)
        mem[k] = int(v.split()[0]) * 1024
    return values, mem

def sample_resources(out,metadata,begin,duration,capture):
    previous = {}; previous_host = None
    base_offset = time.time()-time.monotonic()
    index = 0
    with (out/'resources.csv').open('w') as f, (out/'errors.log').open('w') as errors, concurrent.futures.ThreadPoolExecutor(max_workers=11) as pool:
        w=csv.writer(f)
        w.writerow(['sample','utc','monotonic_s','schedule_lateness_ms','entity','cpu_percent','memory_raw_bytes','memory_working_set_bytes','memory_limit_bytes','load1','status'])
        while not STOP and time.monotonic()-begin < duration:
            target=begin+index
            delay=target-time.monotonic()
            if delay>0:time.sleep(delay)
            if STOP or time.monotonic()-begin>=duration:break
            now=time.monotonic();stamp=utc();late=max(0,now-target)*1000
            offset=time.time()-now
            if abs(offset-base_offset)>0.5:
                metadata['clock_jumps'].append({'utc':stamp,'offset_change_s':offset-base_offset})
                base_offset=offset
            values,mem=host();host_cpu=None
            if previous_host:
                delta=sum(values)-sum(previous_host);idle=values[3]+values[4]-previous_host[3]-previous_host[4]
                if delta>0:host_cpu=100*(delta-idle)/delta
            previous_host=values
            w.writerow([index,stamp,now,late,'host',host_cpu,mem['MemTotal']-mem['MemAvailable'],'',mem['MemTotal'],os.getloadavg()[0],'ok'])
            futures={name:pool.submit(stats,name) for name in NAMES}
            for name,future in futures.items():
                try:
                    s=future.result();current=s['cpu_stats'];cpu=cpu_percent(current,previous.get(name))
                    previous[name]=current
                    raw,working=memory_usage(s.get('memory_stats',{}))
                    w.writerow([index,utc(),time.monotonic(),late,name,cpu,raw,working,s.get('memory_stats',{}).get('limit',''),'','ok'])
                except Exception as exc:
                    metadata['errors']+=1;errors.write(f'{utc()} {name}: {exc}\n');errors.flush()
                    w.writerow([index,utc(),time.monotonic(),late,name,'','','','','','error'])
            try:
                cpu,rss=capture.usage()
                w.writerow([index,utc(),time.monotonic(),late,'tcpdump',cpu,rss,'','','','ok'])
            except Exception as exc:
                metadata['errors']+=1;errors.write(f'{utc()} tcpdump: {exc}\n');errors.flush()
                w.writerow([index,utc(),time.monotonic(),late,'tcpdump','','','','','','error'])
                break
            f.flush()
            index+=1
            # Preserve sampling gaps; do not burst to fabricate missed samples.
            index=max(index,int(time.monotonic()-begin))

def main():
    global STOP
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration', type=int, default=600, help='Monitoring envelope, including human coordination and teardown')
    parser.add_argument('--profile', choices=('classical', 'pqc'), default='classical')
    parser.add_argument('--output-dir', type=Path, help='Explicit directory for a gate-owned run; must not exist')
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('Run with sudo; requires Docker socket access')
    if args.duration <= 0:
        raise SystemExit('duration must be positive')
    root = Path(__file__).resolve().parents[1]
    out = args.output_dir or root/'validation-results'/('vma-resources-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
    out.mkdir(parents=True)
    def stop(sig, frame):
        global STOP
        STOP = True
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    state = json.loads(subprocess.check_output(['docker','inspect',*NAMES], text=True, timeout=15))
    assert all(x['State']['Running'] for x in state), 'Core container not running'
    profiles = {item.split('=',1)[1] for x in state if x['Name']!='/db' and x['Name']!='/upf'
                for item in x['Config'].get('Env',[]) if item.startswith('OGS_TLS_PROFILE=')}
    assert profiles == {args.profile}, 'Runtime does not match requested monitoring profile'
    mapping=SBI_CAPTURE.nf_mapping(state)
    capture=SBI_CAPTURE.Capture(out,mapping)
    capture.start()
    start_utc=utc();begin=time.monotonic()
    metadata = {'nf_ip_map':mapping,'sbi_capture':capture.info,
                'collector_pid':os.getpid(),'collector_start_token':Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19],
                'tcpdump_resource_definition':'entity tcpdump: CPU 100%=one logical CPU; memory_raw_bytes=process RSS; other memory columns empty',
                'gate_version':'1.1.1','start_utc': start_utc, 'duration_limit_s':args.duration,'profile':args.profile,
                'cadence_target_s':1, 'cpu_percent_definition':'container 100%=one logical CPU; host 100%=all CPUs',
                'memory_definition':'raw cgroup usage plus working-set estimate excluding inactive_file; not RSS',
                'images':{x['Name']:x['Image'] for x in state}, 'clock_jumps':[], 'errors':0}
    save_metadata(out/'metadata.json',metadata)
    print('COLLECTOR_READY', start_utc, 'output='+str(out), flush=True)
    try:
        sample_resources(out,metadata,begin,args.duration,capture)
    except Exception as exc:
        metadata['errors']+=1
        (out/'sampling-failure.txt').write_text(str(exc)+'\n')
    finally:
        end=utc();metadata.update(elapsed_s=time.monotonic()-begin)
        try:
            metadata['sbi_capture']=capture.stop()
            summary=SBI_CAPTURE.aggregate(out/'sbi.pcap',mapping,SBI_CAPTURE.time_ns(start_utc),SBI_CAPTURE.time_ns(end),out)
            metadata['sbi_capture']['analysis']=summary
        except Exception as exc:
            metadata['errors']+=1
            metadata['sbi_capture']=capture.info
            metadata['sbi_capture']['failure']=str(exc)
            (out/'sbi-failure.txt').write_text(str(exc)+'\n')
    metadata.update(end_utc=end)
    final_deadline=time.monotonic()+20
    for name in NAMES:
        with (out/(name+'.log')).open('w') as f:
            remaining=final_deadline-time.monotonic()
            if remaining<=0:
                metadata['errors']+=1
                continue
            try:
                r=subprocess.run(['docker','logs','--timestamps','--since='+start_utc,'--until='+end,name],
                                 stdout=f,stderr=subprocess.STDOUT,timeout=min(3,remaining))
                if r.returncode:metadata['errors']+=1
            except subprocess.TimeoutExpired:metadata['errors']+=1
    handshake=[]; warnings=[]
    for name in NAMES:
        for line in (out/(name+'.log')).read_text(errors='replace').splitlines():
            line=re.sub(r'\x1b\[[0-9;]*m','',line)
            if 'Handshake completed:' in line:handshake.append(name+' '+line)
            if name in ('amf','smf') and re.search(r'ERROR|FATAL|WARNING|reject',line,re.I):warnings.append(name+' '+line)
    (out/'tls-handshakes.log').write_text('\n'.join(handshake)+'\n')
    (out/'amf-smf-warnings.log').write_text('\n'.join(warnings)+'\n')
    metadata['handshake_log_events']=len(handshake)
    save_metadata(out/'metadata.json',metadata)
    for path in out.iterdir():path.chmod(0o644)
    print('COLLECTION_SAVED',out,'errors='+str(metadata['errors']),flush=True)
    print('Slice by VM B actual UTC window; this monitoring envelope is not a timed latency experiment.',flush=True)

if __name__=='__main__':
    main()
