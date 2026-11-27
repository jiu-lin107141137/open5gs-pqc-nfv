#!/usr/bin/python3 -I
"""New-deployment-only gate 1.2. Production inputs are frozen by the installer."""
import concurrent.futures
import contextlib
import csv
import datetime as dt
import fcntl
import importlib.util
import json
import hashlib
import math
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import time


def _load(name,file):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(file))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module

L=_load('gate12_legacy','vma_latency_gate.py')
E=_load('gate12_evidence','gate12_evidence.py')
VERSION='1.2.1'
BUILD_COMMIT='b1dae1b8a871d741ba436f8cfcd545aaec898166'
NAMES=L.NAMES
SBI=L.SBI
CORE={n:'qkd-perf-'+n for n in NAMES}
QKDN={n:c for n,c in E.SOURCES.items() if n.startswith('qkdn-')}
Invalid=E.Invalid
Failure=L.Failure
Busy=E.Busy
parse_command=E.parse_command
parse_utc=E.parse_utc
TIMEOUTS={'status':25,'prepare':240,'post-check':180,'abort':90,'logs':20}

def validate_qkdn_manifest(meta):
    try:
        if not re.fullmatch(r'[0-9a-f]{40}',meta['build_commit']):raise ValueError()
        if not re.fullmatch(r'[0-9a-f]{64}',meta['config_sha256']):raise ValueError()
        if not Path(meta['config_file']).is_absolute() or not Path(meta['bundle_dir']).is_absolute():raise ValueError()
        policy=meta['km_policy']
        if set(policy)!={'key_ttl_seconds','delivery_window_seconds'} or any(type(v) is not int or v<=0 for v in policy.values()):raise ValueError()
        if policy['delivery_window_seconds']>=policy['key_ttl_seconds']:raise ValueError()
        hashes=meta['bundle_config_sha256']
        if set(hashes)!=set(QKDN.values()) or any(not re.fullmatch(r'[0-9a-f]{64}',v) for v in hashes.values()):raise ValueError()
        for relative,digest in meta.get('source_sha256',{}).items():
            if Path(relative).is_absolute() or '..' in Path(relative).parts or not re.fullmatch(r'[0-9a-f]{64}',digest):raise ValueError()
    except (KeyError,TypeError,ValueError) as exc:raise ValueError('Invalid QKDN provenance manifest') from exc

class Config:
    """Frozen policy. Accept a JSON path or dict for administrator/unit use."""
    def __init__(self,path):
        try:
            self.data=json.loads(Path(path).read_text()) if not isinstance(path,dict) else json.loads(json.dumps(path))
            d=self.data
            if d.get('compose_project','qkd-perf-validation')!='qkd-perf-validation':raise ValueError('compose project')
            if d['deployment']!='qkd-perf' or not re.fullmatch('[0-9a-f]{40}',d['build_commit']):raise ValueError('deployment/build')
            if type(d['conn_max_age_s']) is not int or d['conn_max_age_s']!=60:raise ValueError('connection policy')
            if d['startup_policy']!={'nrf_warmup_s':0,'nf_warmup_s':10} or d['qkdn_running'] is not True:raise ValueError('startup/QKDN policy')
            if set(d['images'])!=set(NAMES) or any(not re.fullmatch('sha256:[a-f0-9]{64}',v) for v in d['images'].values()):raise ValueError('image pins')
            if set(d['profiles'])!=set(E.PROFILES) or any(not Path(v).is_absolute() for v in d['profiles'].values()):raise ValueError('profile paths')
            if 'qkdn' in d:validate_qkdn_manifest(d['qkdn'])
            clients=d['kme_clients']
            if set(clients)!=set('abcdefghi'):raise ValueError('KME clients')
            if {x['container'] for x in clients.values()}!={CORE[n] for n in SBI}:raise ValueError('KME containers')
            saes={x['sae_id'] for x in clients.values()}
            if len(saes)!=9 or any(not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',s) for s in saes):raise ValueError('SAE identities')
            for node,c in clients.items():
                if c['base_url']!='https://node-'+node+'.qkdn.test:'+str(19611+'abcdefghi'.index(node))+'/api/v1/keys':raise ValueError('KME URL')
                if not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',c['cert_stem']) or '..' in c['cert_stem']:raise ValueError('certificate stem')
                if len(c['peers'])!=8 or set(c['peers'])!=saes-{c['sae_id']}:raise ValueError('KME peers')
        except (KeyError,ValueError,TypeError,OSError) as exc:raise Failure('Invalid frozen gate12 configuration') from exc

    def __getitem__(self,key):return self.data[key]
    def get(self,key,default=None):return self.data.get(key,default)


def counters(logs):
    c=L.counters(logs)
    c['amf_gnb_ues']=c['amf_registered_ues']
    matches=re.findall(r'Number of AMF-UEs is now (\d+)',L.clean(logs.get('amf','')),re.I)
    c['amf_cached_ues']=int(matches[-1]) if matches else None
    c['amf_registered_ues_definition']='Legacy gNB-UE context proxy; not a registered UE gauge. AMF cached contexts are separate.'
    return c


class Gate(L.Gate):
    def __init__(self,state=Path('/var/lib/vma-latency-gate12'),runtime=Path('/opt/vma-latency-gate12/runtime'),evidence=Path('/var/log/vma-latency-gate'),lock=None,config=None):
        super().__init__(state,runtime,evidence,Path(state)/'action.lock' if lock is None else lock)
        self.config=config if isinstance(config,Config) else Config(Path(runtime)/'gate12.json' if config is None else config)

    def inspect(self):
        try:
            result=json.loads(self.docker('inspect',*CORE.values()))
            if not isinstance(result,list) or {x['Name'].lstrip('/') for x in result}!=set(CORE.values()) or len(result)!=11:raise ValueError()
            return result
        except (ValueError,KeyError,TypeError) as exc:raise Failure('Invalid new-deployment inspect response') from exc

    def qkdn_health(self):
        try:
            items=json.loads(self.docker('inspect',*QKDN.values()))
            return len(items)==10 and {x['Name'].lstrip('/') for x in items}==set(QKDN.values()) and all(x['State']['Running'] and x['State'].get('Health',{}).get('Status')=='healthy' for x in items)
        except L.ActionDeadline:raise
        except (Failure,ValueError,KeyError,TypeError):return False

    @staticmethod
    def env(item):return dict(v.split('=',1) for v in item['Config'].get('Env',[]) if '=' in v)

    def nf_qkd_policy(self,items):
        policies=[]
        for item in items:
            if item['Name'].lstrip('/') not in {CORE[n] for n in SBI}:continue
            env=self.env(item);policy={}
            for name,var,default in [('min_remaining_s','OPEN5GS_QKDN_KEY_MIN_REMAINING_S',5),('assumed_lifetime_s','OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S',25)]:
                try:value=float(env.get(var,default))
                except (ValueError,TypeError) as exc:raise Failure('Invalid NF QKD expiry policy') from exc
                if not math.isfinite(value) or value<=0:raise Failure('Invalid NF QKD expiry policy')
                policy[name]=value
            policies.append(policy)
        if len(policies)!=9 or any(p!=policies[0] for p in policies):raise Failure('NF QKD expiry policies differ or are unavailable')
        return policies[0]

    def qkdn_provenance(self):
        meta=self.config.get('qkdn')
        if meta is None:return {}
        try:
            def checked(path,digest):
                if hashlib.sha256(Path(path).read_bytes()).hexdigest()!=digest:raise ValueError('hash mismatch')
            checked(meta['config_file'],meta['config_sha256'])
            config=json.loads(Path(meta['config_file']).read_text())
            if any(config['km'].get(k)!=v for k,v in meta['km_policy'].items()):raise ValueError('topology policy mismatch')
            root=Path(meta['bundle_dir'])
            rows=json.loads(self.docker('inspect',*QKDN.values()))
            if len(rows)!=10 or {r['Name'].lstrip('/') for r in rows}!=set(QKDN.values()):raise ValueError('QKDN identity mismatch')
            for row in rows:
                name=row['Name'].lstrip('/')
                folder='manager-controller' if name==QKDN['qkdn-manager'] else 'node-'+name.split('-')[-2].upper()
                if any(m['Destination'].startswith('/bundle/') and m['Destination']!='/bundle/pki' for m in row['Mounts']):raise ValueError('QKDN bundle overlay mismatch')
                mounts=[m for m in row['Mounts'] if m['Destination']=='/bundle']
                if len(mounts)!=1 or mounts[0]['Type']!='bind' or mounts[0]['RW'] or Path(mounts[0]['Source'])!=root/folder:raise ValueError('QKDN bundle mount mismatch')
                path=root/folder/'deployment.json';checked(path,meta['bundle_config_sha256'][name])
                assigned=json.loads(path.read_text())
                if any(assigned['km'].get(k)!=v for k,v in meta['km_policy'].items()):raise ValueError('assigned policy mismatch')
            for relative,digest in meta.get('source_sha256',{}).items():checked(root.parent/relative,digest)
            return {k:meta[k] for k in ('build_commit','config_sha256','km_policy')}
        except (OSError,KeyError,ValueError,TypeError) as exc:raise Failure('QKDN provenance differs from pinned deployment') from exc

    def kme_audit_logs(self,directory,since,until):
        directory=Path(directory);directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        logs={}
        for name,container in QKDN.items():
            text=self.docker('logs','--timestamps','--since',since,'--until',until,container)
            logs[name]=text;(directory/(name+'.log')).write_text(text)
        return logs

    def status(self):
        items=[];profile=None;age=None;warnings=[];up=False;nf_policy=None;provenance={}
        try:
            items=self.inspect();up=all(x['State']['Running'] for x in items)
            envs=[self.env(x) for x in items if x['Name'].lstrip('/') in {CORE[n] for n in SBI}]
            profiles={v.get('OGS_TLS_PROFILE') for v in envs}
            ages={v.get('OPEN5GS_SBI_CONN_MAX_AGE_S','0') for v in envs}
            if len(profiles)==1 and next(iter(profiles)) in E.PROFILES:profile=next(iter(profiles))
            if len(ages)==1 and re.fullmatch('[0-9]+',next(iter(ages))):age=int(next(iter(ages)))
            actual={x['Name'].lstrip('/').removeprefix('qkd-perf-'):x['Image'] for x in items}
            if actual!=self.config['images']:warnings.append('Runtime images differ from pinned build')
        except L.ActionDeadline:raise
        except (Failure,KeyError,TypeError,ValueError):warnings.append('Core inspection unavailable')
        health=self.qkdn_health()
        try:nf_policy=self.nf_qkd_policy(items)
        except Failure as exc:warnings.append(str(exc))
        provenance=self.qkdn_provenance()
        return dict(ok=True,verb='status',gate_version=VERSION,vma_utc=L.stamp(),deployment='qkd-perf',git_commit=self.config['build_commit'],gate_source_commit=self.config.get('gate_source_commit'),images={x['Name'].lstrip('/').removeprefix('qkd-perf-'):x.get('Image') for x in items},current_profile=profile,conn_max_age_s=age,configured_conn_max_age_s=60,core_up=up,maintenance=(self.state/'maintenance').exists(),busy=self.is_busy(),qkdn={'running':health,'healthy':health,**provenance},nf_qkd_policy=nf_policy,warnings=warnings)

    def logs(self,directory,since=None,until=None):
        directory=Path(directory);directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        result={}
        for name,container in CORE.items():
            args=['logs','--timestamps']
            if since:args+=['--since',since]
            if until:args+=['--until',until]
            text=self.docker(*args,container)
            if since or until:
                selected=[]
                for line in text.splitlines():
                    try:at=L.parse_utc(line.split(' ',1)[0])
                    except L.Invalid:raise Failure('Container log timestamp unavailable')
                    if (not since or at>=L.parse_utc(since)) and (not until or at<L.parse_utc(until)):selected.append(line)
                text='\n'.join(selected)+'\n' if selected else ''
            result[name]=text;(directory/(name+'.log')).write_text(text)
        return result

    def check_zero(self,logs,allow_fresh=False):
        base=super().check_zero(logs,allow_fresh)
        c=counters(logs)
        for key in ('amf_registered_ues','amf_sessions','smf_sessions','upf_sessions','zero'):c[key]=base[key]
        c['amf_gnb_ues']=base['amf_registered_ues']
        return c

    def validate_runtime(self,items,profile):
        try:
            if self.config.get('qkdn') and self.nf_qkd_policy(items)!={'min_remaining_s':5,'assumed_lifetime_s':25}:raise ValueError('NF expiry policy differs from formal defaults')
            indexed={x['Name'].lstrip('/'):x for x in items}
            if set(indexed)!=set(CORE.values()) or len(items)!=11:raise ValueError()
            for n,c in CORE.items():
                x=indexed[c]
                if not x['State']['Running'] or x['Image']!=self.config['images'][n]:raise ValueError()
                if n in SBI:
                    env=self.env(x)
                    if env.get('OPEN5GS_STARTUP_WARMUP_SECONDS')!=('0' if n=='nrf' else '10'):raise ValueError()
                    if env.get('OGS_TLS_PROFILE')!=profile or env.get('OPEN5GS_SBI_CONN_MAX_AGE_S')!='60' or env.get('OPEN5GS_QKDN_FRESH_PER_REQUEST','0')!='0':raise ValueError()
                    networks=x['NetworkSettings']['Networks']
                    if not {'qkd-perf-sbi','qkd-perf-qkdn_qkdn'}<=set(networks):raise ValueError()
            for n,port in [('amf','38412/sctp'),('upf','2152/udp')]:
                bindings=indexed[CORE[n]]['HostConfig']['PortBindings'].get(port,[])
                if not any(p['HostPort']==port.split('/')[0] and p['HostIp'] in ('0.0.0.0','','192.168.203.131') for p in bindings):raise ValueError()
            if 'docker-host.external-ip:192.168.203.131' not in indexed[CORE['upf']]['HostConfig'].get('ExtraHosts',[]):raise ValueError()
            if indexed[CORE['amf']]['NetworkSettings']['Networks']['qkd-perf-sbi'].get('GwPriority')!=100:raise ValueError()
        except (ValueError,KeyError,TypeError) as exc:raise Failure('New core runtime/profile/image/network/binding mismatch') from exc

    def refuse_old_running(self):
        # Read-only discovery: never stop/recreate old logical names.
        names=set(self.docker('ps','--format','{{.Names}}').splitlines())
        if names & set(NAMES):raise Failure('Old deployment is running; administrator must stop it before gate12 prepare')

    def recreate(self,profile):
        if profile not in E.PROFILES:raise Invalid('Invalid profile')
        prefix=['compose','--project-name','qkd-perf-validation','-f',self.config['profiles'][profile]]
        services=[*SBI,'upf']
        self.docker(*prefix,'stop',*services,timeout=90)
        self.docker(*prefix,'up','-d','--no-build','--no-deps','--force-recreate','--pull','never',*services,timeout=180)

    def kme_pool(self):
        def node_pool(c):
            total=0
            for peer in c['peers']:
                stem='/opt/qkdn/sae/pki/'+c['cert_stem']
                response=self.docker('exec',c['container'],'/opt/curl-pqc/bin/curl','-fsS','--connect-timeout','2','--max-time','5','--cacert','/opt/qkdn/sae/pki/ca.crt','--cert',stem+'.crt','--key',stem+'.key',c['base_url']+'/'+peer+'/status',timeout=7)
                try:
                    value=json.loads(response);count=value['stored_key_count']
                    if type(count) is not int or count<0 or type(value.get('key_size')) is not int or value['key_size']!=256:raise ValueError()
                except (ValueError,KeyError,TypeError) as exc:raise Failure('Invalid KME status response') from exc
                total+=count
            return total
        with concurrent.futures.ThreadPoolExecutor(max_workers=9) as pool:
            futures={n:pool.submit(node_pool,c) for n,c in self.config['kme_clients'].items()}
            return {n:f.result() for n,f in futures.items()}

    def pool_or_warning(self,warnings):
        try:return self.kme_pool()
        except L.ActionDeadline:raise
        except (Failure,ValueError,OSError):warnings.append('KME pool query unavailable; quantities are null.');return None

    def tls_probe(self,profile,out):
        groups='X25519' if profile=='classical' else 'X25519MLKEM768'
        argv=['/usr/bin/docker','exec','-i',CORE['nrf'],'/opt/openssl-pqc/bin/openssl','s_client','-connect','nrf.open5gs.org:443','-servername','nrf.open5gs.org','-verify_hostname','nrf.open5gs.org','-verify_return_error','-CAfile','/etc/open5gs/tls/ca.crt','-tls1_3','-groups',groups,'-ciphersuites','TLS_AES_256_GCM_SHA384','-brief']
        p=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
        try:
            application,diagnostics=p.communicate(input=b'',timeout=15)
            diagnostics=diagnostics.decode('utf-8',errors='replace')
            # Keep application bytes separate from algorithm diagnostics.
            (out/'tls-probe-application.bin').write_bytes(application)
            (out/'tls-probe.txt').write_text(diagnostics)
            if p.returncode:raise Failure('Certificate TLS probe failed')
            return diagnostics
        except BaseException:
            with contextlib.suppress(ProcessLookupError):os.killpg(p.pid,signal.SIGKILL)
            p.communicate();raise

    def tls_evidence(self,logs,profile,out):
        found=[]
        for nf in SBI:
            for line in logs.get(nf,'').splitlines():
                if '[SBI-TLS] Handshake completed:' in line:
                    try:found.append(E.validate_handshake(L.clean(line),profile))
                    except E.Failure as exc:raise Failure('Actual handshake does not match profile') from exc
        if not found:raise Failure('Actual handshake evidence unavailable')
        evidence=found[0]
        if profile in ('qkd','pqc-qkd'):evidence.update(signature='none',verification='psk')
        else:
            diagnostics=self.tls_probe(profile,out)
            if not L.verify_tls(diagnostics,profile):raise Failure('Actual certificate TLS proof failed')
            signature=re.search(r'^Signature type: (\S+)\s*$',diagnostics,re.M)
            evidence.update(signature=signature.group(1),verification='OK')
        L.atomic_json(out/'tls-evidence.json',evidence)
        return evidence

    def subscribers(self,out):
        query='JSON.stringify(db.subscribers.find({},{_id:0,imsi:1}).toArray())'
        try:
            records=json.loads(self.docker('exec',CORE['db'],'mongosh','--quiet','open5gs','--eval',query))
            imsis=sorted(x['imsi'] for x in records)
            expected=[str(n) for n in range(1011234567891,1011234567991)]
            expected=[x.zfill(15) for x in expected]
            if imsis!=expected:raise ValueError()
        except (ValueError,KeyError,TypeError) as exc:raise Failure('Expected exact 100 test subscribers') from exc
        (out/'imsis.txt').write_text('\n'.join(imsis)+'\n')
        return dict(count=100,first=imsis[0],last=imsis[-1])

    def active_monitors(self):
        result=[]
        for f in Path('/proc').glob('[0-9]*/cmdline'):
            try:
                args=f.read_bytes().decode().rstrip('\0').split('\0')
                if args and Path(args[0]).name.startswith('python') and any(Path(x).name in ('collect-vma-trial.py','collect-qkd-trial.py') for x in args[1:4]):result.append(int(f.parent.name))
            except (OSError,UnicodeError):pass
        return result

    def monitor_ready(self,dest):
        try:
            m=json.loads((dest/'metadata.json').read_text())
            if m.get('errors') or m.get('clock_jumps'):raise ValueError()
            for key in ('sbi_capture','km_capture'):
                if m[key].get('capture_ready') is not True or not m[key].get('ready_utc'):raise ValueError()
            for filename,required,optional in [('resources.csv',set(NAMES)|{'host','tcpdump'},{'tcpdump-km'}),('qkdn-resources.csv',set(QKDN),set())]:
                with (dest/filename).open() as f:rows=[x for x in csv.DictReader(f) if x['sample']=='0']
                names={x['entity'] for x in rows}
                if not required<=names or names-required-optional or len(rows)!=len(names) or any(x['status']!='ok' for x in rows):raise ValueError()
            L.parse_utc(m['start_utc'].replace('+00:00','Z'))
            return m
        except (OSError,ValueError,KeyError,TypeError) as exc:raise Failure('Monitor initial metadata/samples/captures unavailable') from exc

    def start_monitor(self,s,out):
        dest=out/'monitor';console=out/'monitor-console.log'
        cmd=['/usr/bin/systemd-inhibit','--what=sleep:idle','--mode=block','--why=VM A latency trial','/usr/bin/python3','-I',str(self.runtime/'scripts/collect-qkd-trial.py'),'--duration','1800','--profile',s['profile'],'--output-dir',str(dest)]
        with console.open('w') as f:p=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,start_new_session=True,cwd=str(self.runtime))
        s['monitor']={'pid':p.pid,'start_token':L.process_token(p.pid),'boot_id':L.boot_id(),'directory':str(dest),'console':str(console)}
        if s['monitor']['start_token'] is None:raise Failure('Monitor process disappeared during launch')
        self.save(s)
        for _ in range(60):
            if p.poll() is not None:raise Failure('Monitor exited before readiness')
            try:m=self.monitor_ready(dest)
            except Failure:time.sleep(.5);continue
            start=L.parse_utc(m['start_utc'].replace('+00:00','Z'))
            s['monitoring']={'started_utc':m['start_utc'].replace('+00:00','Z'),'until_utc':(start+dt.timedelta(seconds=1800)).isoformat().replace('+00:00','Z')}
            self.save(s);return
        raise Failure('Monitor did not produce initial samples')

    @staticmethod
    def identity(items):
        return {x['Name']:{'id':x['Id'],'image':x['Image'],'networks':x['NetworkSettings']['Networks']} for x in items}

    def ensure_original_core(self,s):
        items=self.inspect();self.validate_runtime(items,s['profile'])
        if self.identity(items)!=s.get('container_identity'):raise Failure('Core identity/network changed since prepare')

    def prepare(self,profile,run_id):
        if (self.state/'maintenance').exists():raise Failure('Maintenance enabled')
        s=self.new_run(run_id,profile)
        self.refuse_old_running()
        if self.active_monitors():raise Failure('Existing monitor must finish before prepare')
        if not self.qkdn_health():raise Failure('All ten QKDN containers must be healthy')
        self.qkdn_provenance()
        out=self.evidence/run_id;out.mkdir(mode=0o700,parents=True,exist_ok=False)
        self.save(s);self.archive_state(s)
        before=self.logs(out/'before',until=L.stamp());baseline=self.check_zero(before,allow_fresh=True)
        L.atomic_json(out/'before-counters.json',baseline)
        if not baseline['zero']:raise Failure('Previous active core cleanup not established')
        self.recreate(profile)
        items=None;after=None
        for _ in range(60):
            try:
                items=self.inspect();self.validate_runtime(items,profile)
                after=self.logs(out/'baseline',since=s['created_utc'],until=L.stamp())
                registrations=set(re.findall(r'\[([^\[\]]+)\] NF registered \[Heartbeat:',L.clean(after['nrf'])))
                if len(registrations)==8 and any('[SBI-TLS] Handshake completed:' in after[n] for n in SBI):break
            except L.ActionDeadline:raise
            except (Failure,ValueError,KeyError):pass
            time.sleep(1)
        else:raise Failure('New core readiness or eight NF registrations unavailable')
        tls=self.tls_evidence(after,profile,out)
        baseline=self.check_zero(after,allow_fresh=True)
        if not baseline['zero']:raise Failure('New core is not empty')
        if not self.qkdn_health():raise Failure('QKDN health lost during prepare')
        subs=self.subscribers(out)
        pool=self.kme_pool()
        s['kme_pool_before']=pool
        self.start_monitor(s,out)
        # Detect a concurrent administrative recreation before declaring ready.
        final_items=self.inspect();self.validate_runtime(final_items,profile)
        if self.identity(final_items)!=self.identity(items):raise Failure('Core changed during monitor startup')
        s.update(phase='ready',ready_utc=L.stamp(),container_identity=self.identity(items),container_ids={x['Name']:x['Id'] for x in items})
        result=L.response_for(['prepare',profile,run_id],dict(ok=True,profile=profile,profile_verified=True,core_rebuilt=True,ready_utc=s['ready_utc'],baseline=baseline,tls_evidence=tls,subscribers=subs,monitoring=s['monitoring'],conn_policy={'max_age_s':60,'fresh_per_request':False},startup_policy=self.config['startup_policy'],nf_qkd_policy=self.nf_qkd_policy(final_items),qkdn={**self.qkdn_provenance(),'running':True,'healthy':True,'kme_pool':pool,'kme_pool_unit':'sum of eight peer stored_key_count values per local node; 256-bit keys'},evidence_dir=str(out),warnings=['Keep VMware and physical host awake; guest inhibitor cannot prevent host suspension.']))
        self.save(s);self.archive_state(s);L.atomic_json(out/'prepare-response.json',result)
        return result

    def clip_outputs(self,directory,metadata,t0,end):
        """Reaggregate packet counters and resource samples for [t0,end)."""
        collector=_load('gate12_window_collector','collect-qkd-trial.py')
        start_ns=collector.SBI_CAPTURE.time_ns(t0);end_ns=collector.SBI_CAPTURE.time_ns(end)
        try:
            for key,folder,mapping in [('sbi_capture',directory,metadata['nf_ip_map']),('km_capture',directory/'km-capture',{**metadata['kme_nf_ip_map'],**metadata['kme_ip_map']})]:
                for filename in ('sbi-bytes.csv','sbi-nf-totals.csv','sbi-summary.json'):
                    original=folder/filename;full=folder/(original.stem+'-full'+original.suffix)
                    if original.exists() and not full.exists():shutil.copyfile(original,full)
                summary=collector.SBI_CAPTURE.aggregate(folder/'sbi.pcap',mapping,start_ns,end_ns,folder)
                summary['bpf_filter']=metadata[key].get('bpf_filter')
                metadata[key]['analysis']=summary
                L.atomic_json(folder/'sbi-summary.json',summary)
            collector.export_km(directory/'km-capture/sbi-bytes.csv',directory/'km-bytes.csv',metadata['kme_nf_ip_map'],metadata['kme_ip_map'])
            for name in ('resources.csv','qkdn-resources.csv'):
                original=directory/name
                full=directory/(name.removesuffix('.csv')+'-full.csv')
                if not full.exists():original.replace(full)
                with full.open() as src,original.open('w') as dst:
                    reader=csv.DictReader(src);writer=csv.DictWriter(dst,fieldnames=reader.fieldnames,lineterminator='\n');writer.writeheader()
                    for row in reader:
                        at=L.parse_utc(row['utc'].replace('+00:00','Z'))
                        if parse_utc(t0)<=at<parse_utc(end):writer.writerow(row)
            L.atomic_json(directory/'window-metadata.json',dict(window=[t0,end],sbi_capture=metadata['sbi_capture'],km_capture=metadata['km_capture']))
        except (OSError,ValueError,KeyError,TypeError,L.Invalid) as exc:raise Failure('Cannot establish requested-window capture/resource evidence') from exc

    def capture_results(self,directory,metadata,t0,end):
        try:
            if metadata.get('errors') or metadata.get('clock_jumps') or metadata.get('forced_termination'):raise ValueError()
            if L.parse_utc(metadata['end_utc'].replace('+00:00','Z'))<parse_utc(end):raise ValueError()
            warnings=[]
            for key in ('sbi_capture','km_capture'):
                c=metadata[key]
                if L.parse_utc(c['ready_utc'])>parse_utc(t0) or L.parse_utc(c['stop_requested_utc'])<parse_utc(end):raise ValueError()
                drops=c['statistics']['kernel_drops']
                if type(drops) is not int or drops<0:raise ValueError()
                if drops:warnings.append(key+' kernel drops: '+str(drops))
            fields,more=L.capture_fields(directory,metadata);warnings+=more
            for name in ('resources.csv','qkdn-resources.csv','km-bytes.csv'):
                if not (directory/name).is_file():raise ValueError()
            if not (directory/'km-capture/sbi.pcap').is_file():raise ValueError()
            fields.update(resources_file=str(directory/'resources.csv'),qkdn_resources_file=str(directory/'qkdn-resources.csv'),km_traffic_file=str(directory/'km-bytes.csv'),km_capture_drops=metadata['km_capture']['statistics']['kernel_drops'])
            return fields,warnings
        except (ValueError,KeyError,TypeError,L.Invalid) as exc:raise Failure('Invalid monitor metadata or capture coverage') from exc

    def post_check(self,run_id,t0,end,expected):
        s=self.require_run(run_id)
        if s['phase']!='ready':raise Failure('Run was not ready')
        if parse_utc(t0)<L.parse_utc(s['ready_utc']):raise Invalid('Window precedes readiness')
        if parse_utc(end)>L.now()+dt.timedelta(seconds=1):raise Invalid('Window end is in the future')
        if parse_utc(end)>L.parse_utc(s['monitoring']['until_utc']):raise Invalid('Window exceeds monitoring envelope')
        self.ensure_original_core(s)
        self.qkdn_provenance()
        out=self.evidence/run_id
        logs=self.logs(out/'window',t0,end);latest=self.logs(out/'after',until=L.stamp())
        self.stop_monitor(s)
        mdir=Path(s['monitor']['directory'])
        try:metadata=json.loads((mdir/'metadata.json').read_text())
        except (OSError,ValueError) as exc:raise Failure('Monitor metadata unavailable') from exc
        # Validate capture coverage before replacing the full-envelope exports.
        self.capture_results(mdir,metadata,t0,end)
        self.clip_outputs(mdir,metadata,t0,end)
        fields,warnings=self.capture_results(mdir,metadata,t0,end)
        pool_after=self.pool_or_warning(warnings)
        nf_logs={n:logs[n] for n in SBI}
        try:tls=E.summarize_handshakes(nf_logs)
        except E.Failure:tls=None;warnings.append('TLS handshake counters unavailable: malformed evidence.')
        qkd=None
        if s['profile'] in ('qkd','pqc-qkd'):
            try:qkd=E.summarize_qkd(nf_logs,s.get('kme_pool_before'),pool_after,kme_logs=self.kme_audit_logs(out/'kme-window',t0,end),since=t0,until=end)
            except E.Failure:qkd=None;warnings.append('QKD counters unavailable: malformed handshake or KME audit evidence.')
        sessions=L.session_summary(logs['smf'],int(expected));c=self.check_zero(latest)
        errors=[{'nf':n,'line':L.clean(line)} for n in NAMES for line in logs[n].splitlines() if re.search(r'\b(ERROR|FATAL)\b',L.clean(line))]
        L.atomic_json(out/'session-pairs.json',sessions)
        if not sessions['match']:warnings.append('Session count or lifecycle mismatch.')
        if not c['zero']:warnings.append('Active final counters nonzero or unknown.')
        if errors:warnings.append('NF ERROR/FATAL events present.')
        result=L.response_for(['post-check',run_id],dict(ok=True,window=[t0,end],sessions={k:v for k,v in sessions.items() if k not in ('pairs','imsis','distinct_imsis')},counters_after=c,distinct_imsis=sessions['distinct_imsis'],core_errors=errors,tls_new_handshakes=tls['total'] if tls else None,tls_handshakes=tls,qkd=qkd,qkdn={'running':True,'healthy':self.qkdn_health(),'kme_pool_before':s.get('kme_pool_before'),'kme_pool_after':pool_after,'kme_pool_unit':'sum of eight peer stored_key_count values per local node; 256-bit keys'},evidence_dir=str(out),warnings=warnings,**fields))
        self.ensure_original_core(s)
        s.update(phase='finished',finished_utc=L.stamp());self.save(s);self.archive_state(s);L.atomic_json(out/'post-check-response.json',result)
        return result

    def audit(self,args,ok):
        self.state.mkdir(mode=0o700,parents=True,exist_ok=True)
        with (self.state/'gate.log').open('a') as f:f.write(L.stamp()+' '+json.dumps({'verb':args[0],'run_id':args[2] if args[0]=='prepare' else args[1] if len(args)>1 else None,'ok':ok})+'\n')

    def dispatch(self,args):
        # Independent log lock deliberately precedes the inherited action lock.
        if args[0]=='logs':
            self.state.mkdir(mode=0o700,parents=True,exist_ok=True)
            return E.LogReader(self.state/'gate.log',self.state/'logs.lock').read(*args[1:])
        ok=False
        try:
            result=super().dispatch(args);ok=bool(result.get('ok'));return result
        finally:self.audit(args,ok)

Gate12=Gate

def main(argv=None):
    args=sys.argv[1:] if argv is None else argv;parsed=None
    try:
        if len(args)!=1:raise Invalid('Exactly one command string is required')
        parsed=parse_command(args[0])
        if os.geteuid()!=0:raise Failure('Root helper requires the installed sudo policy')
        os.environ.clear();os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin',LANG='C.UTF-8')
        os.chdir('/opt/vma-latency-gate12');os.umask(0o077)
        signal.signal(signal.SIGALRM,lambda *_:(_ for _ in ()).throw(L.ActionDeadline('Action timed out')))
        signal.signal(signal.SIGTERM,lambda *_:(_ for _ in ()).throw(L.ActionDeadline('Action interrupted')))
        signal.alarm(TIMEOUTS[parsed[0]])
        result=Gate().dispatch(parsed);code=0 if result.get('ok') else 1
    except (Invalid,L.Invalid) as exc:result={'ok':False,'error':str(exc)};code=2
    except (Busy,L.Busy) as exc:result={'ok':False,'error':str(exc)};code=3
    except Exception as exc:result={'ok':False,'error':str(exc),'error_type':type(exc).__name__};code=1
    finally:signal.alarm(0)
    if parsed is not None:
        result=dict(result,verb=parsed[0])
        if parsed[0] not in ('status','logs'):result['run_id']=parsed[2] if parsed[0]=='prepare' else parsed[1]
    print(json.dumps(result,separators=(',',':')))
    return code

if __name__=='__main__':sys.exit(main())
