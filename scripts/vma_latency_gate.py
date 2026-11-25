#!/usr/bin/python3 -I
"""Restricted VM A gate. Installed root helper takes exactly one command string."""
from collections import Counter
import contextlib
import csv
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

VERSION = '1.1.1'
NAMES = 'db nrf amf smf ausf udm udr pcf nssf bsf upf'.split()
SBI = 'nrf amf smf ausf udm udr pcf nssf bsf'.split()
TIMEOUTS = {'status':15, 'prepare':300, 'post-check':120, 'abort':90}
ENVELOPE = 1800
ANSI = re.compile(r'\x1b\[[0-9;]*m')

class Invalid(ValueError):pass
class Failure(RuntimeError):pass
class Busy(Failure):pass
class Deadline(Failure):pass
class ActionDeadline(Deadline):pass

def now():return dt.datetime.now(dt.timezone.utc)
def stamp():return now().isoformat(timespec='microseconds').replace('+00:00','Z')
def clean(s):return ANSI.sub('',s)

def parse_utc(text):
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z',text):
        raise Invalid('UTC must be ISO-8601 with Z')
    try:return dt.datetime.fromisoformat(re.sub(r'(\.\d{6})\d+',r'\1',text[:-1])+'+00:00')
    except ValueError as e:raise Invalid('Invalid calendar time') from e

def parse_command(command):
    if not isinstance(command,str) or len(command)>512 or not re.fullmatch(r'[a-zA-Z0-9 .:\-]+',command):
        raise Invalid('Unsupported command characters')
    args=command.split(' ')
    if any(not a for a in args):raise Invalid('Use single spaces between arguments')
    sizes={'status':1,'prepare':3,'post-check':5,'abort':2}
    if args[0] not in sizes or len(args)!=sizes[args[0]]:raise Invalid('Unknown command or argument count')
    if args[0]=='status':return args
    idx=2 if args[0]=='prepare' else 1
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{5,80}',args[idx]):raise Invalid('Invalid run_id')
    if args[0]=='prepare' and args[1] not in ('classical','pqc'):raise Invalid('Invalid profile')
    if args[0]=='post-check':
        a,b=map(parse_utc,args[2:4])
        if not 0<(b-a).total_seconds()<=ENVELOPE:raise Invalid('Invalid window duration')
        if not re.fullmatch(r'[0-9]{1,7}',args[4]):raise Invalid('Invalid expected_sessions')
    return args

def response_for(args,payload):
    result=dict(payload,verb=args[0])
    if args[0]!='status':result['run_id']=args[2] if args[0]=='prepare' else args[1]
    return result

def capture_fields(directory,metadata):
    capture=metadata.get('sbi_capture',{})
    stats=capture.get('statistics',{})
    drops=stats.get('kernel_drops')
    if not isinstance(drops,int) or drops<0:raise Failure('Missing or invalid SBI capture drop statistics')
    directory=Path(directory)
    if not all((directory/name).is_file() for name in ('sbi.pcap','sbi-bytes.csv')):
        raise Failure('Missing SBI pcap or bytes CSV')
    warnings=[]
    if drops:warnings.append(f'SBI capture kernel drops: {drops}; bytes are observed lower-bound data.')
    if stats.get('interface_drops'):warnings.append('SBI capture interface drops: '+str(stats['interface_drops']))
    if capture.get('analysis',{}).get('totals',{}).get('tcp_payload_unknown_packets'):
        warnings.append('Fragmented TCP packets: some auxiliary TCP payload totals are unknown; IP bytes retained.')
    return {'sbi_bytes_file':str(directory/'sbi-bytes.csv'),'sbi_pcap_file':str(directory/'sbi.pcap'),
            'capture_drops':drops},warnings

def session_summary(log,expected):
    s=clean(log)
    made=Counter(re.findall(r'UE SUPI\[imsi-(\d+)\] DNN\[internet\] IPv4\[([^\]]+)\]',s))
    freed=Counter(re.findall(r'Removed Session: UE IMSI:\[imsi-(\d+)\] DNN:\[internet:\d+\] IPv4:\[([^\]]+)\]',s))
    a,b=sum(made.values()),sum(freed.values())
    return {'established':a,'released':b,'paired':sum((made & freed).values()),'expected':expected,
            'match':a==b==expected and made==freed,'distinct_imsis':len({imsi for imsi,ip in made}),
            'imsis':sorted({imsi for imsi,ip in made}),
            'unmatched_established':[list(k)+[v] for k,v in (made-freed).items()],
            'unmatched_released':[list(k)+[v] for k,v in (freed-made).items()],
            'pairs':[{'imsi':imsi,'ip':ip,'established':made[(imsi,ip)],'released':freed[(imsi,ip)]}
                     for imsi,ip in sorted(set(made)|set(freed))]}

def counters(logs):
    result={}
    for name,label,key in [('amf','gNB-UEs','amf_registered_ues'),('amf','AMF-Sessions','amf_sessions'),
                           ('smf','SMF-Sessions','smf_sessions'),('upf','UPF-sessions','upf_sessions')]:
        vals=re.findall(r'Number of '+re.escape(label)+r' is now (\d+)',clean(logs.get(name,'')),re.I)
        result[key]=int(vals[-1]) if vals else None
    result['zero']=all(x==0 for x in result.values())
    return result

def verify_tls(text,profile):
    signature='rsa_pss_rsae_sha256' if profile=='classical' else 'mldsa65'
    group=r'(?:Peer Temp Key: X25519,|Negotiated TLS1\.3 group: X25519\s*$)' if profile=='classical' else r'Negotiated TLS1\.3 group: X25519MLKEM768\s*$'
    return all(re.search(pattern,text,re.M) for pattern in [r'^Protocol version: TLSv1\.3\s*$',
        r'^Verification: OK\s*$',r'^Verified peername: nrf\.open5gs\.org\s*$',
        '^Signature type: '+signature+r'\s*$',group])

def run_bounded(argv,timeout=30,log=None):
    """No shell; kill the whole group on timeout, interruption or action deadline."""
    p=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,start_new_session=True)
    try:
        output,_=p.communicate(timeout=timeout)
    except BaseException as exc:
        with contextlib.suppress(ProcessLookupError):os.killpg(p.pid,signal.SIGKILL)
        p.communicate()
        if isinstance(exc,subprocess.TimeoutExpired):raise Deadline('Subprocess timed out') from exc
        raise
    if log is not None:Path(log).write_text(output)
    if p.returncode:raise Failure('Subprocess failed: '+Path(argv[0]).name+' (see evidence)')
    return output

def atomic_json(path,data):
    path=Path(path);tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,indent=2)+'\n');os.chmod(tmp,0o600);tmp.replace(path)

def process_token(pid):
    try:return Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split()[19]
    except (OSError,IndexError):return None

def boot_id():return Path('/proc/sys/kernel/random/boot_id').read_text().strip()

class Gate:
    def __init__(self,state=Path('/var/lib/vma-latency-gate'),runtime=Path('/opt/vma-latency-gate/runtime'),
                 evidence=Path('/var/log/vma-latency-gate'),lock=Path('/var/lib/vma-latency-gate/action.lock')):
        self.state,self.runtime,self.evidence,self.lock=map(Path,(state,runtime,evidence,lock))
        self.current=None

    def load(self):
        f=self.state/'active.json'
        return json.loads(f.read_text()) if f.exists() else None

    def save(self,value):
        self.state.mkdir(mode=0o700,parents=True,exist_ok=True)
        atomic_json(self.state/'active.json',value)
        self.current=value

    def require_run(self,run_id):
        s=self.load()
        if not s or s['run_id']!=run_id:raise Invalid('run_id does not match active run')
        if s['phase'] not in ('preparing','ready','failed'):raise Invalid('Run already finalized')
        return s

    def new_run(self,run_id,profile):
        if (self.state/'runs'/ (run_id+'.json')).exists():raise Invalid('run_id already used')
        s=self.load()
        if s and s['phase'] in ('preparing','ready','failed'):raise Failure('Previous run must be finalized or aborted first')
        return {'run_id':run_id,'profile':profile,'phase':'preparing','created_utc':stamp(),'boot_id':boot_id()}

    def docker(self,*args,timeout=20):return run_bounded(['/usr/bin/docker',*args],timeout=timeout)

    def inspect(self):
        return json.loads(self.docker('inspect',*NAMES))

    def logs(self,directory,since=None,until=None):
        directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        result={}
        for name in NAMES:
            args=['logs','--timestamps']
            if since:args+=['--since='+since]
            if until:args+=['--until='+until]
            result[name]=self.docker(*args,name)
            (directory/(name+'.log')).write_text(result[name])
        return result

    def is_busy(self):
        self.lock.parent.mkdir(parents=True,exist_ok=True)
        with self.lock.open('a') as f:
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);return False
            except BlockingIOError:return True

    def status(self):
        up=False;profile=None;warnings=[]
        try:
            items=self.inspect();up=all(x['State']['Running'] for x in items)
            profiles={v.split('=',1)[1] for x in items if x['Name'].lstrip('/') in SBI
                      for v in x['Config'].get('Env',[]) if v.startswith('OGS_TLS_PROFILE=')}
            if len(profiles)==1 and next(iter(profiles)) in ('classical','pqc'):profile=next(iter(profiles))
        except Deadline:raise
        except Failure:warnings.append('Core inspection unavailable')
        commit=(self.runtime.parent/'source-commit.txt').read_text().strip()
        return response_for(['status'],{'ok':True,'gate_version':VERSION,'vma_utc':stamp(),'current_profile':profile,'core_up':up,
                'maintenance':(self.state/'maintenance').exists(),'busy':self.is_busy(),'git_commit':commit,'warnings':warnings})

    def active_monitors(self):
        # Refuse manual collectors too; never signal an unowned process.
        result=[]
        for f in Path('/proc').glob('[0-9]*/cmdline'):
            try:
                args=f.read_bytes().decode().rstrip('\0').split('\0')
                if args and Path(args[0]).name.startswith('python') and any(Path(x).name=='collect-vma-trial.py' for x in args[1:4]):
                    result.append(int(f.parent.name))
            except (OSError,UnicodeError):pass
        return result

    def archive_state(self,s):
        (self.state/'runs').mkdir(mode=0o700,exist_ok=True)
        atomic_json(self.state/'runs'/(s['run_id']+'.json'),s)

    def start_monitor(self,s,out):
        dest=out/'monitor';console=out/'monitor-console.log'
        cmd=['/usr/bin/systemd-inhibit','--what=sleep:idle','--mode=block','--why=VM A latency trial',
             '/usr/bin/python3','-I',str(self.runtime/'scripts/collect-vma-trial.py'),
             '--duration',str(ENVELOPE),'--profile',s['profile'],'--output-dir',str(dest)]
        with console.open('w') as f:
            p=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,start_new_session=True,
                               cwd=str(self.runtime))
        s['monitor']={'pid':p.pid,'start_token':process_token(p.pid),'boot_id':boot_id(),
                      'directory':str(dest),'console':str(console)}
        if s['monitor']['start_token'] is None:raise Failure('Monitor process disappeared during launch')
        self.save(s)
        for _ in range(40):
            if p.poll() is not None:raise Failure('Monitor exited before readiness')
            if (dest/'metadata.json').exists() and (dest/'resources.csv').exists():
                with (dest/'resources.csv').open() as f:rows=list(csv.DictReader(f))
                initial=[x for x in rows if x['sample']=='0']
                if len(initial)==13 and {x['entity'] for x in initial}==set(NAMES)|{'host','tcpdump'} and all(x['status']=='ok' for x in initial):
                    m=json.loads((dest/'metadata.json').read_text())
                    if not m.get('sbi_capture',{}).get('capture_ready'):raise Failure('SBI capture not ready')
                    started=m['start_utc']
                    until=(dt.datetime.fromisoformat(started)+dt.timedelta(seconds=ENVELOPE)).isoformat().replace('+00:00','Z')
                    s['monitoring']={'started_utc':started.replace('+00:00','Z'),'until_utc':until}
                    self.save(s);return
            time.sleep(.5)
        raise Failure('Monitor did not produce initial samples')

    def stop_monitor(self,s):
        m=s.get('monitor')
        if not m:return
        dest=Path(m['directory']);meta=dest/'metadata.json'
        if meta.exists() and json.loads(meta.read_text()).get('end_utc'):return
        if m['boot_id']!=boot_id() or process_token(m['pid'])!=m['start_token']:
            raise Failure('Monitor ownership lost; no unrelated process was signalled')
        if os.getpgid(m['pid'])!=m['pid']:raise Failure('Unexpected monitor process group')
        data=json.loads(meta.read_text()) if meta.exists() else {}
        collector=data.get('collector_pid')
        if (not isinstance(collector,int) or process_token(collector)!=data.get('collector_start_token')
                or os.getpgid(collector)!=m['pid']):
            # Startup/ownership failure: never pretend this is a complete capture.
            with contextlib.suppress(ProcessLookupError):os.killpg(m['pid'],signal.SIGTERM)
            raise Failure('Collector identity unavailable; monitor group stopped without claiming capture completeness')
        os.kill(collector,signal.SIGTERM)
        for _ in range(60):
            if meta.exists() and json.loads(meta.read_text()).get('end_utc'):return
            time.sleep(.5)
        if process_token(m['pid'])==m['start_token'] and os.getpgid(m['pid'])==m['pid']:
            with contextlib.suppress(ProcessLookupError):os.killpg(m['pid'],signal.SIGKILL)
        data=json.loads(meta.read_text()) if meta.exists() else {}
        data.update(end_utc=stamp(),errors=data.get('errors',0)+1,forced_termination=True)
        atomic_json(meta,data)
        raise Failure('Monitor forced to stop; collection is incomplete')

    def subscribers(self,out):
        query='JSON.stringify(db.subscribers.find({},{_id:0,imsi:1}).toArray())'
        records=json.loads(self.docker('exec','db','mongosh','--quiet','open5gs','--eval',query))
        imsis=sorted(x['imsi'] for x in records)
        if not imsis or any(not re.fullmatch('[0-9]{15}',x) for x in imsis) or len(imsis)!=len(set(imsis)):
            raise Failure('Subscriber inventory invalid')
        (out/'imsis.txt').write_text('\n'.join(imsis)+'\n')
        return {'count':len(imsis),'first':imsis[0],'last':imsis[-1]}

    def check_zero(self,logs,allow_fresh=False):
        c=counters(logs)
        if allow_fresh:
            for name,key,marker,activity in [
                ('amf','amf_registered_ues','AMF initialize...done',r'Number of gNB-UEs|\[gmm\]|InitialUEMessage'),
                ('amf','amf_sessions','AMF initialize...done',r'Number of AMF-Sessions|\[gmm\]|InitialUEMessage'),
                ('smf','smf_sessions','SMF initialize...done',r'Number of SMF-Sessions|UE SUPI\['),
                ('upf','upf_sessions','UPF initialize...done',r'Number of UPF-sessions|Session Establishment Request')]:
                if c[key] is None and marker in logs[name] and not re.search(activity,logs[name],re.I):c[key]=0
            c['zero']=all(c[k]==0 for k in ('amf_registered_ues','amf_sessions','smf_sessions','upf_sessions'))
        return c

    def prepare(self,profile,run_id):
        if (self.state/'maintenance').exists():raise Failure('Maintenance enabled')
        s=self.new_run(run_id,profile)
        if self.active_monitors():raise Failure('Existing monitor must finish before prepare')
        out=self.evidence/run_id;out.mkdir(mode=0o700,parents=True,exist_ok=False)
        self.save(s);self.archive_state(s)
        before=self.logs(out/'before',until=stamp())
        # A full startup marker with no UE activity is explicit initial empty-core evidence.
        baseline=self.check_zero(before,allow_fresh=True)
        atomic_json(out/'before-counters.json',baseline)
        if not baseline['zero']:raise Failure('Previous core cleanup not established; see before-counters.json')
        run_bounded(['/bin/bash',str(self.runtime/'scripts/prepare-cross-vm-core.sh'),profile],
                    timeout=260,log=out/'prepare.log')
        reports=list((self.runtime/'validation-results').glob('clean-restart-'+profile+'-*/nrf-handshake.txt'))
        if not reports:raise Failure('Missing TLS verification evidence')
        report=max(reports,key=lambda p:p.stat().st_mtime)
        if report.stat().st_mtime<parse_utc(s['created_utc']).timestamp():raise Failure('Stale TLS evidence')
        tls=report.read_text(errors='replace')
        (out/'tls-evidence.txt').write_text(tls)
        application=report.with_name('nrf-application.bin')
        if application.is_file():(out/'tls-probe-application.bin').write_bytes(application.read_bytes())
        if not verify_tls(tls,profile):raise Failure('Actual TLS algorithms do not match requested profile')
        items=self.inspect()
        if not all(x['State']['Running'] for x in items):raise Failure('Not all core containers running')
        for x in items:
            if x['Name'].lstrip('/') in SBI and 'OGS_TLS_PROFILE='+profile not in x['Config'].get('Env',[]):
                raise Failure('Runtime profile mismatch')
        after=self.logs(out/'baseline',until=stamp());baseline=self.check_zero(after,allow_fresh=True)
        if not baseline['zero']:raise Failure('New core is not empty')
        subs=self.subscribers(out)
        self.start_monitor(s,out)
        s.update(phase='ready',ready_utc=stamp(),container_ids={x['Name']:x['Id'] for x in items})
        response=response_for(['prepare',profile,run_id],{'ok':True,'profile_verified':True,'profile':profile,'ready_utc':s['ready_utc'],
                  'tls_evidence':{'file':str(out/'tls-evidence.txt'),'protocol':'TLSv1.3',
                    'group':'X25519' if profile=='classical' else 'X25519MLKEM768',
                    'signature':'rsa_pss_rsae_sha256' if profile=='classical' else 'mldsa65','verification':'OK'},
                  'baseline':baseline,'subscribers':subs,'monitoring':s['monitoring'],
                  'evidence_dir':str(out),'warnings':['Keep VMware and physical host awake; guest inhibitor cannot prevent host suspension.']})
        self.save(s);self.archive_state(s);atomic_json(out/'prepare-response.json',response)
        return response

    def ensure_original_core(self,s):
        ids={x['Name']:x['Id'] for x in self.inspect()}
        if ids!=s.get('container_ids'):raise Failure('Core containers changed since prepare')

    def post_check(self,run_id,t0,end,expected):
        s=self.require_run(run_id)
        if s['phase']!='ready':raise Failure('Run was not ready')
        if parse_utc(t0)<parse_utc(s['ready_utc']):raise Invalid('Window precedes readiness')
        if parse_utc(end)>now()+dt.timedelta(seconds=1):raise Invalid('Window end is in the future')
        if parse_utc(end)>parse_utc(s['monitoring']['until_utc']):raise Invalid('Window exceeds monitoring envelope')
        self.ensure_original_core(s)
        out=self.evidence/run_id
        logs=self.logs(out/'window',t0,end)
        latest=self.logs(out/'after',until=stamp())
        self.stop_monitor(s)
        mdir=Path(s['monitor']['directory']);metadata=json.loads((mdir/'metadata.json').read_text())
        if metadata.get('errors') or metadata.get('clock_jumps'):raise Failure('Monitoring errors or clock jump; inspect metadata')
        if parse_utc(metadata['end_utc'].replace('+00:00','Z'))<parse_utc(end):raise Failure('Monitoring ended before requested window')
        capture=metadata.get('sbi_capture',{})
        if (not capture.get('ready_utc') or not capture.get('stop_requested_utc')
                or parse_utc(capture['ready_utc'])>parse_utc(t0)
                or parse_utc(capture['stop_requested_utc'])<parse_utc(end)):
            raise Failure('SBI capture does not cover requested post-check window')
        sessions=session_summary(logs['smf'],int(expected));c=counters(latest)
        errors=[{'nf':n,'line':clean(line)} for n in NAMES for line in logs[n].splitlines()
                if re.search(r'\b(ERROR|FATAL)\b',clean(line))]
        tls=[n+' '+clean(line) for n in SBI for line in logs[n].splitlines() if 'Handshake completed:' in line]
        (out/'tls-new-handshakes.log').write_text('\n'.join(tls)+'\n')
        atomic_json(out/'session-pairs.json',sessions)
        warnings=[]
        sbi_fields,sbi_warnings=capture_fields(mdir,metadata)
        warnings.extend(sbi_warnings)
        if not sessions['match']:warnings.append('Session count or lifecycle mismatch; not a VM A execution failure.')
        if not c['zero']:warnings.append('Final counters nonzero or unknown; inspect evidence before another prepare.')
        if errors:warnings.append('NF ERROR/FATAL events present.')
        result=response_for(['post-check',run_id],{'ok':True,'sessions':{k:v for k,v in sessions.items() if k not in ('pairs','imsis','distinct_imsis')},
                'counters_after':c,'distinct_imsis':sessions['distinct_imsis'],'core_errors':errors,
                'tls_new_handshakes':len(tls),'resources_file':str(mdir/'resources.csv'),
                'evidence_dir':str(out),'warnings':warnings,**sbi_fields})
        s.update(phase='finished',finished_utc=stamp());self.save(s);self.archive_state(s)
        atomic_json(out/'post-check-response.json',result)
        return result

    def abort(self,run_id):
        s=self.require_run(run_id);out=self.evidence/run_id
        problems=[]
        try:self.stop_monitor(s)
        except ActionDeadline:raise
        except Failure as e:problems.append(str(e))
        try:self.logs(out/'abort',until=stamp())
        except ActionDeadline:raise
        except Failure as e:problems.append(str(e))
        s.update(phase='aborted',finished_utc=stamp());self.save(s);self.archive_state(s)
        result=response_for(['abort',run_id],{'ok':not problems,'evidence_dir':str(out),
                'warnings':problems+['Core and remote UE traffic were not stopped.']})
        atomic_json(out/'abort-response.json',result)
        return result

    def dispatch(self,args):
        if args[0]=='status':return self.status()
        self.state.mkdir(mode=0o700,parents=True,exist_ok=True)
        with self.lock.open('a') as f:
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise Busy('Another action is in progress')
            try:
                if args[0]=='prepare':return self.prepare(*args[1:])
                if args[0]=='post-check':return self.post_check(*args[1:])
                return self.abort(args[1])
            except (Failure,OSError,ValueError) as e:
                if self.current and args[0]=='prepare':
                    self.current.update(phase='failed',error=type(e).__name__)
                    self.save(self.current);self.archive_state(self.current)
                raise

def main(argv=None):
    args=sys.argv[1:] if argv is None else argv
    parsed=None
    try:
        if len(args)!=1:raise Invalid('Exactly one command string is required')
        parsed=parse_command(args[0])
        if os.geteuid()!=0:raise Failure('Root helper requires the installed sudo policy')
        # Untrusted SSH/sudo environment never controls root execution.
        os.environ.clear();os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin',HOME='/root',LANG='C.UTF-8')
        os.chdir('/opt/vma-latency-gate')
        os.umask(0o077)
        signal.signal(signal.SIGALRM,lambda *_:(_ for _ in ()).throw(ActionDeadline('Action timed out')))
        signal.signal(signal.SIGTERM,lambda *_:(_ for _ in ()).throw(ActionDeadline('Action interrupted')))
        signal.alarm(TIMEOUTS[parsed[0]])
        result=Gate().dispatch(parsed);code=0 if result.get('ok') else 1
    except Invalid as e:result={'ok':False,'error':str(e)};code=2
    except Busy as e:result={'ok':False,'error':str(e)};code=3
    except Exception as e:result={'ok':False,'error':str(e),'error_type':type(e).__name__};code=1
    finally:signal.alarm(0)
    if parsed is not None:result=response_for(parsed,result)
    print(json.dumps(result,separators=(',',':')))
    return code

if __name__=='__main__':sys.exit(main())
