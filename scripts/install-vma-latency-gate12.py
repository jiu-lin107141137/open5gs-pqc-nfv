#!/usr/bin/python3 -I
"""Administrator-only gate12 installer; never reachable as an SSH verb."""
import argparse,contextlib,datetime,fcntl,hashlib,importlib.util,json,os,pathlib,re,shutil,subprocess,sys
from pathlib import Path
_spec=importlib.util.spec_from_file_location('gate12_install_base',Path(__file__).with_name('install-vma-latency-gate.py'))
base=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(base)
copy_regular=base.copy_regular
SBI='nrf amf smf ausf udm udr pcf nssf bsf'.split();NAMES=['db',*SBI,'upf'];PROFILES=('classical','pqc','qkd','pqc-qkd')
ROOT=Path(__file__).resolve().parents[1];DEPLOY=Path('/opt/vma-latency-gate12');STATE=Path('/var/lib/vma-latency-gate12');EVIDENCE=Path('/var/log/vma-latency-gate');HELPER=Path('/usr/local/libexec/vma-latency-gate-root')
SCRIPTS=['vma_latency_gate.py','vma_latency_gate12.py','gate12_evidence.py','collect-vma-trial.py','collect-qkd-trial.py','sbi_capture.py','provision-test-subscribers.py']
def capture(args,timeout=30):return subprocess.check_output(args,text=True,stderr=subprocess.STDOUT,timeout=timeout)
def compose_definition(profile,runtime,images,clients):
 if profile not in PROFILES:raise ValueError('Unknown profile')
 runtime=Path(runtime);kind={'classical':'rsa-certs','pqc':'mldsa-certs','qkd':'ecdsa-certs','pqc-qkd':'mldsa-certs'}[profile]
 services={'db':{'container_name':'qkd-perf-db','image':images['db'],'pull_policy':'never','restart':'no','command':['mongod','--bind_ip','0.0.0.0','--port','27017'],'networks':{'open5gs':{'aliases':['db.open5gs.org']}},'volumes':['db_data:/data/db','db_config:/data/configdb']}}
 for index,nf in enumerate(SBI):
  client=clients['abcdefghi'[index]]
  env={'OGS_TLS_PROFILE':profile,'OPEN5GS_SBI_CONN_MAX_AGE_S':'60','OPEN5GS_QKDN_FRESH_PER_REQUEST':'0','OPEN5GS_QKDN_KEY_MIN_REMAINING_S':'5','OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S':'25','OPEN5GS_STARTUP_WARMUP_SECONDS':'0' if nf=='nrf' else '10','OPEN5GS_NF_EXECUTABLE':'open5gs-'+nf+'d','OPEN5GS_QKDN_PKI_DIR':'/opt/qkdn/sae/pki','OPEN5GS_QKDN_PEER_MAP':'/etc/open5gs/qkdn-peers.json','OPEN5GS_QKDN_KEYS_URL':client['base_url'],'OPEN5GS_QKDN_SAE_ID':client['sae_id']}
  network={'open5gs':{'aliases':[nf+'.open5gs.org']},'qkdn':{}}
  if nf=='amf':network['open5gs']['gw_priority']=100
  services[nf]={'container_name':'qkd-perf-'+nf,'image':images[nf],'pull_policy':'never','restart':'no','entrypoint':['/bin/sh','/opt/open5gs-qkdn-warmup.sh'],'command':['-c','/etc/open5gs/custom/'+nf+'.yaml'],'environment':env,'networks':network,'configs':[{'source':nf+'_config','target':'/etc/open5gs/custom/'+nf+'.yaml'}],'volumes':[str(runtime/'credentials'/kind)+':/etc/open5gs/tls:ro',str(runtime/'credentials/qkdn'/('sae-SAE-'+nf.upper()))+':/opt/qkdn/sae:ro',str(runtime/'configs/qkdn-peers.json')+':/etc/open5gs/qkdn-peers.json:ro',str(runtime/'scripts/open5gs-qkdn-warmup.sh')+':/opt/open5gs-qkdn-warmup.sh:ro']}
  if nf=='amf':services[nf]['ports']=['0.0.0.0:38412:38412/sctp']
 services['upf']={'container_name':'qkd-perf-upf','image':images['upf'],'pull_policy':'never','restart':'no','command':['-c','/etc/open5gs/custom/upf.yaml'],'networks':{'open5gs':{'aliases':['upf.open5gs.org']}},'extra_hosts':{'docker-host.external-ip':'192.168.203.131'},'ports':['0.0.0.0:2152:2152/udp'],'privileged':True,'cap_add':['NET_ADMIN'],'configs':[{'source':'upf_config','target':'/etc/open5gs/custom/upf.yaml'}]}
 return {'name':'qkd-perf-validation','services':services,'networks':{'open5gs':{'external':True,'name':'qkd-perf-sbi'},'qkdn':{'external':True,'name':'qkd-perf-qkdn_qkdn'}},'volumes':{'db_data':{'name':'qkd-perf-db_data'},'db_config':{'name':'qkd-perf-db_config'}},'configs':{n+'_config':{'file':str(runtime/'configs'/ (n+'.yaml'))} for n in [*SBI,'upf']}}
def freeze(source,runtime,images,build_commit,gate_commit,qkdn=None):
 base.secure_dir(runtime)
 for name in SCRIPTS:copy_regular(ROOT/'scripts'/name,runtime/'scripts'/name)
 copy_regular(source/'docker-open5gs/images/common/open5gs-qkdn-warmup.sh',runtime/'scripts/open5gs-qkdn-warmup.sh')
 for nf in [*SBI,'upf']:copy_regular(source/f'docker-open5gs/configs/basic/{nf}.yaml',runtime/f'configs/{nf}.yaml')
 copy_regular(source/'qkdn/config/open5gs-qkdn-peer-map.json',runtime/'configs/qkdn-peers.json')
 for dirname in ['rsa-certs','mldsa-certs','ecdsa-certs']:
  for name in ['ca.crt']+[n+ext for n in SBI for ext in ['.crt','.key']]:copy_regular(source/dirname/name,runtime/'credentials'/dirname/name)
 clients={}
 for i,nf in enumerate(SBI):
  sae='SAE-'+nf.upper();bundle=source/'qkdn/dist/qkd-perf-qkdn/bundles'/('sae-'+sae);pki=bundle/'pki';identities=json.loads((pki/'identities.json').read_text());stem=identities[sae]
  if not isinstance(stem,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',stem):raise ValueError('Invalid PKI identity stem')
  # SAE bundles contain only their own private key; never copy the offline CA key.
  selected=[pki/'ca.crt',pki/'identities.json',pki/(stem+'.key'),*pki.glob('[0-9]*.crt')]
  for p in dict.fromkeys(selected):copy_regular(p,runtime/'credentials/qkdn'/('sae-'+sae)/'pki'/p.name)
  clients['abcdefghi'[i]]={'container':'qkd-perf-'+nf,'sae_id':sae,'base_url':f'https://node-{chr(97+i)}.qkdn.test:{19611+i}/api/v1/keys','cert_stem':stem,'peers':['SAE-'+n.upper() for n in SBI if n!=nf]}
 profiles={}
 base.secure_dir(runtime/'deployment')
 for profile in PROFILES:
  p=runtime/'deployment'/(profile+'.json');base.write_root(p,json.dumps(compose_definition(profile,runtime,images,clients),indent=2)+'\n');capture(['/usr/bin/docker','compose','-f',str(p),'config','--quiet']);profiles[profile]=str(p)
 cfg={'deployment':'qkd-perf','compose_project':'qkd-perf-validation','build_commit':build_commit,'gate_source_commit':gate_commit,'images':images,'conn_max_age_s':60,'startup_policy':{'nrf_warmup_s':0,'nf_warmup_s':10},'qkdn_running':True,'profiles':profiles,'kme_clients':clients}
 if qkdn is not None:cfg['qkdn']=qkdn
 base.write_root(runtime/'gate12.json',json.dumps(cfg,indent=2)+'\n')
 manifest={str(p.relative_to(runtime)):hashlib.sha256(p.read_bytes()).hexdigest() for p in runtime.rglob('*') if p.is_file()};base.write_root(DEPLOY/'manifest.json',json.dumps(manifest,indent=2)+'\n');return cfg

def entrypoint():
 return '''#!/usr/bin/python3 -I
import importlib.util,sys
p='/opt/vma-latency-gate12/runtime/scripts/vma_latency_gate12.py'
s=importlib.util.spec_from_file_location('installed_gate12',p)
m=importlib.util.module_from_spec(s);sys.modules[s.name]=m;s.loader.exec_module(m)
sys.exit(m.main())
'''
def inactive(state):
 p=Path(state)/'active.json'
 if p.exists() and json.loads(p.read_text()).get('phase') in ('preparing','ready','failed'):raise ValueError('Finalize/abort active run before installation or rollback')
def rollback():
 with contextlib.ExitStack() as stack:
  for lockpath in [Path('/var/lib/vma-latency-gate/action.lock'),STATE/'action.lock',STATE/'install.lock']:
   lock=stack.enter_context(lockpath.open('a'));fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  inactive('/var/lib/vma-latency-gate');inactive(STATE)
  backup=DEPLOY/'backup-1.1.1/root-helper'
  if not backup.is_file():raise ValueError('No original gate backup')
  base.write_root(HELPER,backup.read_text(),0o755)
 print('Restored original gate root helper. New core/volumes/evidence were not changed; do not prepare old core while new core is running.')
def main(argv=None):
 parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--source-checkout',type=Path);parser.add_argument('--build-manifest',type=Path);parser.add_argument('--build-commit');parser.add_argument('--qkdn-manifest',type=Path);parser.add_argument('--rollback',action='store_true');args=parser.parse_args(argv)
 if os.geteuid()!=0:raise SystemExit('Run as local administrator')
 os.umask(0o077)
 if args.rollback:return rollback()
 if not args.source_checkout or not args.build_manifest or not args.build_commit or not re.fullmatch('[0-9a-f]{40}',args.build_commit):raise ValueError('Explicit source checkout/build manifest/full build commit required')
 if not args.qkdn_manifest:raise ValueError('Explicit QKDN deployment manifest required')
 manifest_stat=args.qkdn_manifest.lstat()
 if args.qkdn_manifest.is_symlink() or manifest_stat.st_uid!=0 or manifest_stat.st_mode & 0o022:raise ValueError('QKDN manifest must be a root-owned regular file without group/other writes')
 if not args.qkdn_manifest.is_file():raise ValueError('QKDN manifest must be a regular file')
 qkdn=json.loads(args.qkdn_manifest.read_text())
 spec=importlib.util.spec_from_file_location('gate12_manifest_validation',ROOT/'scripts/vma_latency_gate12.py');backend=importlib.util.module_from_spec(spec);spec.loader.exec_module(backend);backend.validate_qkdn_manifest(qkdn)
 source=args.source_checkout
 if not source.is_absolute() or any(p.is_symlink() for p in [source,*source.parents]):raise ValueError('Source path must be absolute without symlinks')
 # Require the gate source to have an exact code commit, unlike the historical deployment marker.
 if capture(['/usr/bin/git','-c','safe.directory='+str(ROOT),'-C',str(ROOT),'status','--porcelain']).strip():raise ValueError('Commit gate source before installing')
 gate_commit=capture(['/usr/bin/git','-c','safe.directory='+str(ROOT),'-C',str(ROOT),'rev-parse','HEAD']).strip()
 inactive('/var/lib/vma-latency-gate');inactive(STATE)
 if Path('/etc/sudoers.d/vma-latency-gate').read_text()!=base.sudo_policy():raise ValueError('Existing sudo policy differs; no policy changes made')
 if Path('/etc/ssh/authorized_keys/vma-gate').read_text()!=base.authorized_key():raise ValueError('Existing authorized key differs; no key changes made')
 for p in [DEPLOY,STATE]:base.secure_dir(p)
 base.secure_dir(EVIDENCE,0o755)
 with contextlib.ExitStack() as stack:
  for lockpath in [Path('/var/lib/vma-latency-gate/action.lock'),STATE/'action.lock',STATE/'install.lock']:
   lock=stack.enter_context(lockpath.open('a'));fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  inactive('/var/lib/vma-latency-gate');inactive(STATE)
  state=json.loads(capture(['/usr/bin/docker','inspect',*['qkd-perf-'+n for n in NAMES]]));assert all(x['State']['Running'] for x in state),'All new core containers must be running before snapshot'
  old=json.loads(capture(['/usr/bin/docker','inspect',*NAMES]));assert not any(x['State']['Running'] for x in old),'Old core is running'
  images={x['Name'].removeprefix('/qkd-perf-'):x['Image'] for x in state};record=json.loads(args.build_manifest.read_text())
  for nf in [*SBI,'upf']:
   expected=record.get('qkd-perf-'+nf+':'+args.build_commit[:7]);assert expected and images[nf]==expected,'Active image does not match supplied build manifest: '+nf
  backup=DEPLOY/'backup-1.1.1'
  if not backup.exists():
   if b"VERSION = '1.1.1'" not in HELPER.read_bytes():raise ValueError('Unexpected initial gate version; refusing to mislabel backup')
   base.secure_dir(backup);copy_regular(HELPER,backup/'root-helper',0o755);copy_regular('/usr/local/bin/vma-latency-gate',backup/'launcher',0o755)
  runtime=DEPLOY/'runtime';oldruntime=None
  if runtime.exists():
   oldruntime=DEPLOY/('runtime-before-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'));runtime.rename(oldruntime)
  original=HELPER.read_bytes();original_mode=HELPER.stat().st_mode & 0o777
  try:
   cfg=freeze(source,runtime,images,args.build_commit,gate_commit,qkdn)
   # Preflight candidate while the old exposed helper still remains installed.
   candidate=DEPLOY/'candidate-root-helper';base.write_root(candidate,entrypoint(),0o755)
   p=subprocess.run([str(candidate),'status'],capture_output=True,text=True,timeout=25);result=json.loads(p.stdout);assert p.returncode==0 and result.get('ok') and result.get('gate_version')=='1.2.1',(p.returncode,p.stdout,p.stderr)
   base.write_root(HELPER,entrypoint(),0o755)
   p=subprocess.run(['/usr/sbin/runuser','-u','vma-gate','--','/usr/bin/env','SSH_ORIGINAL_COMMAND=status','/usr/local/bin/vma-latency-gate'],capture_output=True,text=True,timeout=30)
   exposed=json.loads(p.stdout);assert p.returncode==0 and exposed.get('ok') and exposed.get('gate_version')=='1.2.1',(p.stdout,p.stderr)
  except BaseException:
   base.write_root(HELPER,original.decode(),original_mode)
   if runtime.exists():runtime.rename(DEPLOY/('failed-runtime-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')))
   if oldruntime is not None:oldruntime.rename(runtime)
   raise
 # Status after releasing locks must truthfully show busy false.
 p=subprocess.run(['/usr/sbin/runuser','-u','vma-gate','--','/usr/bin/env','SSH_ORIGINAL_COMMAND=status','/usr/local/bin/vma-latency-gate'],capture_output=True,text=True,timeout=25);status=json.loads(p.stdout);assert p.returncode==0 and status['ok'] and not status['busy'],(p.stdout,p.stderr)
 report={'installed_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'gate_source_commit':gate_commit,'image_build_commit':args.build_commit,'images':images,'runtime':str(runtime),'ssh_and_sudo_policy_changed':False,'launcher_changed':False,'rollback_helper':str(backup/'root-helper'),'status':status};base.write_root(DEPLOY/'installation-report.json',json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2))
if __name__=='__main__':main()
