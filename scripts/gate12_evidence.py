"""Restricted gate 1.2 protocol, observed evidence and bounded read-only logs.

Invalid is an input error; Busy is the independent logs lock conflict; Failure
is an evidence/runtime error. No certificate signature is inferred from KEX.
"""
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time

class Invalid(ValueError): pass
class Failure(RuntimeError): pass
class Busy(Failure): pass

SOURCES={n:'qkd-perf-'+n for n in 'nrf amf smf ausf udm udr pcf nssf bsf upf'.split()}
SOURCES.update({'qkdn-manager':'qkd-perf-qkdn-manager-1', **{'qkdn-node-'+n:'qkd-perf-qkdn-node-'+n+'-1' for n in 'abcdefghi'}})
PROFILES={'classical':('x25519','no','dhe'),'pqc':('x25519mlkem768','no','dhe'),'qkd':('none','yes','psk_ke'),'pqc-qkd':('x25519mlkem768','yes','psk_dhe_ke')}

def parse_utc(text):
    if not isinstance(text,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z',text):
        raise Invalid('Invalid UTC format')
    try: return dt.datetime.fromisoformat(text[:-1]+'+00:00')
    except ValueError as exc: raise Invalid('Invalid calendar time') from exc

def parse_command(command):
    if not isinstance(command,str) or len(command)>512 or not re.fullmatch(r'[a-zA-Z0-9 .:\-]+',command): raise Invalid('Unsupported command characters')
    args=command.split(' ')
    sizes={'status':1,'prepare':3,'post-check':5,'abort':2,'logs':4}
    if any(not x for x in args) or args[0] not in sizes or len(args)!=sizes[args[0]]: raise Invalid('Unknown command or argument count')
    verb=args[0]
    if verb=='logs':
        if args[1] not in SOURCES and args[1]!='gate': raise Invalid('Invalid source')
        a,b=map(parse_utc,args[2:4])
        if not 0<(b-a).total_seconds()<=3600: raise Invalid('Invalid logs window')
    elif verb!='status':
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{5,80}',args[2] if verb=='prepare' else args[1]): raise Invalid('Invalid run_id')
        if verb=='prepare' and args[1] not in PROFILES: raise Invalid('Invalid profile')
        if verb=='post-check':
            a,b=map(parse_utc,args[2:4])
            if not 0<(b-a).total_seconds()<=1800: raise Invalid('Invalid window duration')
            if not re.fullmatch(r'[0-9]{1,7}',args[4]): raise Invalid('Invalid expected_sessions')
    return args

def parse_handshake(line):
    if '[SBI-TLS] Handshake completed:' not in line: raise Failure('Not a handshake summary')
    fields=dict(re.findall(r'\b(TLS|Group|Cipher|PSK|KEX|Peer)=([^,\s]+)',line))
    if any(k not in fields for k in ('TLS','Group','Cipher','PSK','KEX','Peer')): raise Failure('Incomplete handshake summary')
    return {**{dest:fields[src] for src,dest in [('TLS','protocol'),('Group','group'),('Cipher','cipher'),('PSK','psk'),('KEX','kex'),('Peer','peer')]},'summary':line}

def _norm(s): return re.sub('[^a-z0-9]','',s.lower())

def validate_handshake(line,profile):
    if profile not in PROFILES: raise Invalid('Invalid profile')
    ev=parse_handshake(line)
    group,psk,kex=PROFILES[profile]
    expected={'protocol':'TLSv1.3','cipher':'TLS_AES_256_GCM_SHA384','group':group,'psk':psk,'kex':kex}
    if any(_norm(ev[k])!=_norm(v) for k,v in expected.items()): raise Failure('Handshake does not match requested profile')
    return ev

def summarize_handshakes(logs):
    out=dict(total=0,by_kex={},psk_yes=0,psk_no=0,other_cipher=0,failed=0,by_nf={})
    for nf,log in logs.items():
        count=0
        for line in log.splitlines():
            out['failed']+=line.count('SBI TLS handshake failed')
            if '[SBI-TLS] Handshake completed:' not in line: continue
            ev=parse_handshake(line)
            count+=1; out['total']+=1
            k=ev['kex']; out['by_kex'][k]=out['by_kex'].get(k,0)+1
            if ev['psk'].lower() in ('yes','no'): out['psk_'+ev['psk'].lower()]+=1
            out['other_cipher']+=ev['cipher']!='TLS_AES_256_GCM_SHA384'
        out['by_nf'][nf]=count
    return out

def summarize_qkd(logs,pool_before=None,pool_after=None,kme_logs=None,since=None,until=None):
    text='\n'.join(logs.values())
    needles={'keys_consumed':'[QKDN-PSK] SBI client connection key identity fingerprint=', 'prefetched':'[QKDN-PSK] SBI client prefetched key identity fingerprint=', 'key_request_failures':'QKDN key request failed','no_prefetched_key':'No prefetched QKD key','certificate_refused':'Certificate handshake refused for QKD SBI peer'}
    counts={k:text.count(v) for k,v in needles.items()}
    # request_key emits one of these mutually exclusive failure outcomes.
    # The later provider/prefetch summary is not another failed API request.
    counts['key_request_failures']+=len(re.findall(r'QKDN key request returned HTTP [0-9]{3}\b',text))
    counts['key_request_failures']+=text.count('QKDN key API returned an invalid key response')
    counts['keys_discarded']=text.count('[QKDN-PSK] SBI client discarded expiring prefetched key')
    counts['expiry_source']={source:len(re.findall(r'\[QKDN-PSK\] SBI client prefetched key identity fingerprint=[^\n]*\bexpiry='+source+r'\b',text)) for source in ('kme','assumed')}
    failures={}
    for log in (kme_logs or {}).values():
        for line in log.splitlines():
            try:
                timestamp,body=line.split(' ',1)
                timestamp=re.sub(r'(\.\d{6})\d+Z$',r'\1Z',timestamp)
                at=parse_utc(timestamp)
                if since and at<parse_utc(since) or until and at>=parse_utc(until):continue
                event=json.loads(body)
                if event.get('event')!='etsi014':continue
                if type(event.get('status')) is not int:raise ValueError()
                if event['status']==200:continue
                operation,reason=event['operation'],event['reason']
                if not isinstance(operation,str) or not isinstance(reason,str) or not re.fullmatch(r'[a-z0-9_]+',operation) or not re.fullmatch(r'[a-z0-9_]+',reason):raise ValueError()
                key=operation+'/'+reason;failures[key]=failures.get(key,0)+1
            except (ValueError,KeyError,TypeError):
                if '"etsi014"' in line:raise Failure('Malformed KME audit evidence')
    counts['kme_failures_by_reason']=failures
    return {**counts,'fallback_handshakes':summarize_handshakes(logs)['psk_no'],'kme_pool_before':pool_before,'kme_pool_after':pool_after}

class LogReader:
    MAX_LINES=5000
    MAX_BYTES=2*1024*1024
    TIMEOUT=15

    def __init__(self,gate_log:Path,lock:Path):
        self.gate_log=Path(gate_log); self.lock=Path(lock)

    def _chunks(self,source,since,until):
        if source=='gate':
            try:
                with self.gate_log.open('rb') as f:
                    while True:
                        chunk=f.read(65536)
                        if not chunk: break
                        yield chunk
            except FileNotFoundError: return
            return
        proc=None
        try:
            proc=subprocess.Popen(['docker','logs','--timestamps','--since',since,'--until',until,SOURCES[source]],stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout,selectors.EVENT_READ)
                deadline=time.monotonic()+self.TIMEOUT
                while True:
                    remain=deadline-time.monotonic()
                    if remain<=0: raise Failure('Logs timeout')
                    if not sel.select(remain): raise Failure('Logs timeout')
                    chunk=os.read(proc.stdout.fileno(),65536)
                    if not chunk: break
                    yield chunk
            if proc.wait(timeout=max(.01,deadline-time.monotonic()))!=0: raise Failure('Docker logs failed')
        except (OSError,subprocess.TimeoutExpired) as exc: raise Failure('Cannot read logs') from exc
        finally:
            if proc is not None:
                if proc.poll() is None: proc.kill()
                proc.wait()
                proc.stdout.close()

    def read(self,source,since,until):
        # Record even rejected requests using bounded metadata, never command text.
        result=None
        try:
            parse_command('logs '+source+' '+since+' '+until)
            with self.lock.open('a') as lock:
                try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError as exc: raise Busy('Logs busy') from exc
                lines=[]; size=0; redacted=0; pem=False; truncated=False
                start,end=map(parse_utc,(since,until))
                deadline=time.monotonic()+self.TIMEOUT
                pending=b''
                chunks=self._chunks(source,since,until)
                def accept(raw):
                    nonlocal size,redacted,pem,truncated
                    line=raw.decode('utf-8',errors='replace').rstrip('\r')
                    secret_block=pem or 'PRIVATE KEY' in line
                    if '-----BEGIN ' in line and 'PRIVATE KEY' in line: pem=True
                    if '-----END ' in line and 'PRIVATE KEY' in line: pem=False
                    # Docker itself filters its stream. Gate file uses [since,until).
                    if source=='gate':
                        token=line.split(' ',1)[0]
                        try: timestamp=parse_utc(re.sub(r'(\.\d{6})\d+Z$',r'\1Z',token))
                        except Invalid: return True
                        if not start<=timestamp<end: return True
                    if len(lines)>=self.MAX_LINES or size+len(raw)+1>self.MAX_BYTES:
                        truncated=True; return False
                    size+=len(raw)+1
                    hide=secret_block or bool(re.search(r'\b(?:CLIENT_RANDOM|[A-Z0-9_]*TRAFFIC_SECRET[A-Z0-9_]*)\b',line))
                    if re.search(r'(?i)\b(?:key|key_material|qkd_key|secret|keys)\b[\s\"\x27:=\[]+(?:[0-9a-f]{32,}|[A-Za-z0-9+/]{40,}={0,2})(?=[\s\"\x27,}\]]|$)',line): hide=True
                    body=re.sub(r'^\S+Z\s+', '', line).strip().strip('"\x27,').strip()
                    if re.fullmatch(r'[A-Za-z0-9+/]{40,}={0,2}',body): hide=True
                    if hide: redacted+=1; line='[redacted]'
                    lines.append(line)
                    return True
                try:
                    stopped=False
                    for chunk in chunks:
                        if time.monotonic()>deadline: raise Failure('Logs timeout')
                        pending+=chunk
                        while b'\n' in pending:
                            raw,pending=pending.split(b'\n',1)
                            if not accept(raw): stopped=True; break
                        if stopped: break
                        if len(pending)>self.MAX_BYTES: truncated=True; break
                    else:
                        if pending: accept(pending)
                finally: chunks.close()
                result=dict(ok=True,verb='logs',source=source,window=[since,until],lines=lines,line_count=len(lines),truncated=truncated,redacted=redacted)
                return result
        finally:
            stamp=dt.datetime.now(dt.timezone.utc).isoformat().replace('+00:00','Z')
            safe_source=source if source in SOURCES or source=='gate' else 'invalid'
            window=[v if isinstance(v,str) and re.fullmatch(r'[0-9T:.Z-]{1,40}',v) else 'invalid' for v in (since,until)]
            with self.gate_log.open('a') as audit:
                audit.write(stamp+' '+json.dumps(dict(verb='logs',source=safe_source,window=window,line_count=result['line_count'] if result else 0,ok=result is not None))+'\n')
