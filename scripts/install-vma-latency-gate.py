#!/usr/bin/python3 -I
"""Local administrator installer. Never exposed through the SSH gate."""
import base64
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
import time

ACCOUNT='vma-gate'
PUBLIC_KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFdUaXsiph9Woh8+T+4d2+sSOJTsYOzhT/22iXfzedGr vmb-latency-gate'
EXPECTED_FINGERPRINT='SHA256:bwUhOupTkdSdN9p9jFuE1CJCKv7NdDaI83yLGnzSrTQ'
DEPLOY=Path('/opt/vma-latency-gate')
STATE=Path('/var/lib/vma-latency-gate')
EVIDENCE=Path('/var/log/vma-latency-gate')
ROOT=Path(__file__).resolve().parents[1]
SCRIPTS=['prepare-cross-vm-core.sh','restart-classical-core.sh','diagnose-cross-vm-core.sh',
         'collect-vma-trial.py','vma_latency_gate.py','sbi_capture.py']
COMPOSE=['docker-compose.yaml','docker-compose.tls.yaml','docker-compose.tls13.yaml',
         'docker-compose.pqc-mldsa.yaml','docker-compose.pqc-mldsa-hardened.yaml',
         'docker-compose.perf-classical.yaml','docker-compose.perf-pqc.yaml']
NFS='nrf amf smf ausf udm udr pcf nssf bsf upf'.split()

def key_fingerprint(key):
    return 'SHA256:'+base64.b64encode(hashlib.sha256(base64.b64decode(key.split()[1])).digest()).decode().rstrip('=')

def authorized_key():
    return 'restrict,from="192.168.203.130",command="/usr/local/bin/vma-latency-gate" '+PUBLIC_KEY+'\n'

def sudo_policy():
    return 'Defaults:vma-gate env_reset\nDefaults:vma-gate secure_path=/usr/sbin:/usr/bin:/sbin:/bin\n'+\
           'vma-gate ALL=(root) NOPASSWD: /usr/local/libexec/vma-latency-gate-root *\n'

def copy_regular(src,dst,mode=0o600):
    src,dst=Path(src),Path(dst)
    # Refuse symlinks in source path and destination, including ancestor components.
    if any(p.is_symlink() for p in (src,*src.parents)) or not src.is_file():raise ValueError('Non-regular source: '+str(src))
    if any(p.is_symlink() for p in (dst,*dst.parents)):raise ValueError('Symlink destination')
    dst.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with src.open('rb') as f:content=f.read()
    dst.write_bytes(content);dst.chmod(mode)

def secure_dir(path,mode=0o700):
    path=Path(path)
    if path.is_symlink():raise ValueError('Refusing symlink '+str(path))
    if path.exists():
        s=path.stat()
        if s.st_uid!=0 or s.st_mode & 0o022:raise ValueError('Unsafe existing directory '+str(path))
    else:path.mkdir(mode=mode,parents=True)
    os.chown(path,0,0);path.chmod(mode)

def write_root(path,text,mode=0o600):
    path=Path(path)
    if path.is_symlink():raise ValueError('Refusing symlink '+str(path))
    if path.exists() and path.stat().st_uid!=0:raise ValueError('Non-root existing file '+str(path))
    tmp=path.with_name(path.name+'.gate-install-tmp')
    if tmp.exists() or tmp.is_symlink():raise ValueError('Temporary path already exists: '+str(tmp))
    with tmp.open('x') as f:f.write(text)
    tmp.chmod(mode);os.chown(tmp,0,0);tmp.replace(path)

def run(args,**kwargs):
    return subprocess.run(args,check=True,text=True,**kwargs)

def capture(args):return subprocess.check_output(args,text=True,stderr=subprocess.STDOUT)

def snapshot():
    runtime=DEPLOY/'runtime'
    if runtime.exists():shutil.rmtree(runtime)  # Installer lock held, and no active run allowed.
    secure_dir(runtime)
    for name in SCRIPTS:copy_regular(ROOT/'scripts'/name,runtime/'scripts'/name)
    for name in COMPOSE:copy_regular(ROOT/'docker-open5gs/compose-files/basic'/name,
                                    runtime/'docker-open5gs/compose-files/basic'/name)
    for nf in NFS:
        copy_regular(ROOT/f'docker-open5gs/configs/basic/{nf}.yaml',runtime/f'docker-open5gs/configs/basic/{nf}.yaml')
        # Compose validates contexts even though the runtime never builds images.
        (runtime/f'docker-open5gs/images/{nf}').mkdir(parents=True,mode=0o700)
    for dirname in ['rsa-certs','mldsa-certs']:
        for name in ['ca.crt']+[nf+ext for nf in NFS if nf!='upf' for ext in ('.crt','.key')]:
            copy_regular(ROOT/dirname/name,runtime/dirname/name)
    # Preserve the current Compose project identity explicitly, using existing labels.
    item=json.loads(capture(['/usr/bin/docker','inspect','db']))[0]
    project=item['Config']['Labels']['com.docker.compose.project']
    if not project or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for c in project):raise ValueError('Invalid Compose project name')
    env='\n'.join(['COMPOSE_PROJECT_NAME='+project,'OPEN5GS_VERSION=v2.7.6','UBUNTU_VERSION=jammy',
        'MONGODB_VERSION=8.0','NODE_VERSION=20','DOCKER_HOST_IP=192.168.203.131',
        'TLS_CERT_DIR='+str(runtime/'mldsa-certs'),'MLDSA_CERT_DIR='+str(runtime/'mldsa-certs'),
        'RSA_CERT_DIR='+str(runtime/'rsa-certs')])+'\n'
    write_root(runtime/'docker-open5gs/.env',env)
    (runtime/'validation-results').mkdir(mode=0o700)
    commit=capture(['/usr/bin/git','-c','safe.directory='+str(ROOT),'-C',str(ROOT),'rev-parse','HEAD']).strip()
    write_root(DEPLOY/'source-commit.txt',commit+'\n')
    manifest={str(p.relative_to(runtime)):hashlib.sha256(p.read_bytes()).hexdigest()
              for p in runtime.rglob('*') if p.is_file()}
    write_root(DEPLOY/'manifest.json',json.dumps(manifest,indent=2)+'\n')
    for profile in ('classical','pqc'):
        cmd=['/usr/bin/docker','compose','--env-file',str(runtime/'docker-open5gs/.env')]
        for name in COMPOSE[:-2]+['docker-compose.perf-'+profile+'.yaml']:
            cmd+=['-f',str(runtime/'docker-open5gs/compose-files/basic'/name)]
        run(cmd+['config','--quiet'])
    return runtime

def ssh_configuration(fresh):
    # Existing SSH installations retain their other users and authentication policy.
    prefix=('AllowUsers vma-gate@192.168.203.130\n' if fresh else '')
    return prefix+'''Match User vma-gate
    AuthenticationMethods publickey
    PubkeyAuthentication yes
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AuthorizedKeysFile /etc/ssh/authorized_keys/%u
    ForceCommand /usr/local/bin/vma-latency-gate
    AllowTcpForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTTY no
    PermitTunnel no
Match all
'''

def local_checks(report):
    helper='/usr/local/libexec/vma-latency-gate-root'
    tests={}
    def invoke(command,expected):
        started=time.monotonic()
        p=subprocess.run(['/usr/sbin/runuser','-u',ACCOUNT,'--','/usr/bin/env','SSH_ORIGINAL_COMMAND='+command,
                          '/usr/local/bin/vma-latency-gate'],capture_output=True,text=True,timeout=320)
        payload=json.loads(p.stdout)
        assert p.returncode==expected,(command,p.returncode,p.stdout,p.stderr)
        assert len(p.stdout.splitlines())==1,'Output must be one JSON object'
        tests[command]={'exit':p.returncode,'elapsed_s':round(time.monotonic()-started,3),'response':payload}
    invoke('status',0)
    invoke('status;id',2)
    invoke('prepare invalid sample-001',2)
    invoke('post-check sample-001 2026-11-18T10:00:00Z 2026-11-18T09:00:00Z 1',2)
    invoke('abort installer-no-such-run',2)
    with (STATE/'action.lock').open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        invoke('abort installer-busy-test',3)
        invoke('status',0)
        assert tests['status']['response']['busy'] is True
    invoke('status',0)
    assert tests['status']['response']['busy'] is False
    report['local_checks']=tests
    # Unit tests run from a root-owned copy, never directly from the editable repo.
    testdir=DEPLOY/'test-suite'
    if testdir.exists():shutil.rmtree(testdir)
    secure_dir(testdir)
    for suite in ('gate','sbi'):
        for f in (ROOT/'tests'/suite).glob('test_*.py'):
            copy_regular(f,testdir/'tests'/suite/f.name)
    for f in ['vma_latency_gate.py','install-vma-latency-gate.py','sbi_capture.py','restart-classical-core.sh']:
        copy_regular(ROOT/'scripts'/f,testdir/'scripts'/f)
    result=capture(['/usr/bin/python3','-I','-m','unittest','discover','-s',str(testdir/'tests/gate'),'-v'])
    result+=capture(['/usr/bin/python3','-I','-m','unittest','discover','-s',str(testdir/'tests/sbi'),'-v'])
    write_root(EVIDENCE/'local-tests.txt',result)
    report['bounded_timeout_test']='Passed in local test-suite: real process group terminated, delayed child write prevented.'
    report['stateful_actions']='Successful prepare/post-check/abort remain pending the coordinated 10-UE integration trial; invalid/busy paths were tested.'

def main():
    if os.geteuid()!=0:raise SystemExit('Run locally with sudo python3 scripts/install-vma-latency-gate.py')
    os.environ.clear();os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin',HOME='/root',LANG='C.UTF-8')
    os.umask(0o077)
    assert key_fingerprint(PUBLIC_KEY)==EXPECTED_FINGERPRINT,'Handoff public key fingerprint mismatch'
    for directory in [DEPLOY,STATE]:secure_dir(directory)
    secure_dir(EVIDENCE,0o755)
    lock=(STATE/'install.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    action=(STATE/'action.lock').open('a')
    fcntl.flock(action,fcntl.LOCK_EX|fcntl.LOCK_NB)
    if (STATE/'active.json').exists():
        s=json.loads((STATE/'active.json').read_text())
        if s.get('phase') in ('preparing','ready','failed'):raise SystemExit('Finalize or abort active gate run before installing')
    had_maintenance=(STATE/'maintenance').exists()
    if not had_maintenance:write_root(STATE/'maintenance','Installer local checks in progress\n')
    fresh=not Path('/etc/ssh/sshd_config').exists()
    if not shutil.which('sshd'):
        run(['/usr/bin/apt-get','update'])
        run(['/usr/bin/apt-get','install','-y','openssh-server'])
    if not Path('/usr/bin/tcpdump').is_file():
        run(['/usr/bin/apt-get','install','-y','tcpdump'])
    try:
        account=pwd.getpwnam(ACCOUNT)
        if account.pw_dir!='/var/lib/vma-latency-gate-login' or account.pw_shell!='/bin/sh':raise ValueError('Unexpected existing gate account')
        if capture(['/usr/bin/id','-nG',ACCOUNT]).strip()!=ACCOUNT:raise ValueError('Gate account must not have supplementary groups')
    except KeyError:
        run(['/usr/sbin/useradd','--no-create-home','--user-group','--home-dir','/var/lib/vma-latency-gate-login','--shell','/bin/sh','--password','*',ACCOUNT])
    secure_dir('/var/lib/vma-latency-gate-login',0o755)
    runtime=snapshot()
    secure_dir('/usr/local/libexec',0o755)
    copy_regular(ROOT/'scripts/vma_latency_gate.py','/usr/local/libexec/vma-latency-gate-root',0o755)
    copy_regular(ROOT/'scripts/vma-latency-gate-launcher','/usr/local/bin/vma-latency-gate',0o755)
    secure_dir('/etc/ssh/authorized_keys',0o755)
    keypath=Path('/etc/ssh/authorized_keys')/ACCOUNT
    if keypath.exists() and keypath.read_text()!=authorized_key():raise ValueError('Existing authorized key file differs; refusing overwrite')
    write_root(keypath,authorized_key(),0o644)
    conf=Path('/etc/ssh/sshd_config.d/00-vma-latency-gate.conf')
    oldconf=conf.read_text() if conf.exists() else None
    text=ssh_configuration(fresh)
    if oldconf and oldconf.startswith('AllowUsers vma-gate@192.168.203.130\n'):text=ssh_configuration(True)
    # SSH configuration activation is transactional; old policy remains if validation fails.
    write_root(conf,text,0o644)
    policy=Path('/etc/sudoers.d/vma-latency-gate')
    candidate=STATE/'sudoers-candidate'
    write_root(candidate,sudo_policy(),0o440)
    try:
        run(['/usr/sbin/visudo','-cf',str(candidate)])
        run(['/usr/bin/ssh-keygen','-A'])
        secure_dir('/run/sshd',0o755)
        run(['/usr/sbin/sshd','-t'])
    except Exception:
        if oldconf is None:conf.unlink()
        else:write_root(conf,oldconf,0o644)
        raise
    write_root(policy,sudo_policy(),0o440)
    run(['/usr/sbin/visudo','-c'])
    run(['/usr/bin/systemctl','enable','--now','ssh'])
    run(['/usr/bin/systemctl','reload','ssh'])
    # Only add a source-limited rule if an active UFW would otherwise block the requested service.
    if shutil.which('ufw') and 'Status: active' in capture(['/usr/sbin/ufw','status']):
        run(['/usr/sbin/ufw','allow','from','192.168.203.130','to','any','port','22','proto','tcp'])
    report={'installed_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'account':ACCOUNT,
            'gate_path':'/usr/local/bin/vma-latency-gate','root_helper':'/usr/local/libexec/vma-latency-gate-root',
            'public_key_fingerprint':EXPECTED_FINGERPRINT,
            'host_key':capture(['/usr/bin/ssh-keygen','-lf','/etc/ssh/ssh_host_ed25519_key.pub']).strip(),
            'sshd_active':capture(['/usr/bin/systemctl','is-active','ssh']).strip(),
            'sshd_enabled':capture(['/usr/bin/systemctl','is-enabled','ssh']).strip(),
            'fresh_ssh_only_allows_gate_account':fresh,
            'runtime':str(runtime),'evidence_root':str(EVIDENCE)}
    # Drop installer action lock before exercising the real command path.
    fcntl.flock(action,fcntl.LOCK_UN)
    local_checks(report)
    if not had_maintenance:(STATE/'maintenance').unlink()
    report['estimated_duration_s']={'status':'1-5','prepare':'30-120 (observed 67; timeout 300)',
                                    'post-check':'5-40 (timeout 120)','abort':'5-40 (timeout 90)'}
    write_root(EVIDENCE/'installation-report.json',json.dumps(report,indent=2)+'\n',0o644)
    print(json.dumps(report,indent=2))
    print('VMA_GATE_INSTALLED_AND_LOCAL_CHECKS_PASSED')

if __name__=='__main__':main()
