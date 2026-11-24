"""Prepare isolated server/SAE bundles. Never overwrite a deployment or copy state."""
import copy
import ipaddress
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile


def run_openssl(*args):
    return subprocess.run(['openssl', *map(str, args)], check=True, capture_output=True, timeout=30)


def provision(directory, config, days):
    directory.mkdir(mode=0o700)
    profile = config.get('tls_profile', 'pqc')
    if profile not in ('pqc', 'classical'):
        raise ValueError("tls_profile must be 'pqc' or 'classical'")
    key_args = (['-newkey', 'ML-DSA-65'] if profile == 'pqc' else
                ['-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256'])
    run_openssl('req', '-x509', *key_args, '-noenc', '-keyout', directory/'ca.key',
        '-out', directory/'ca.crt', '-days', days, '-subj', '/CN=QKDN deployment CA',
        '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
        *(('-sha256',) if profile == 'classical' else ()))
    manifest = {}
    servers = [config['controller'], *config['nodes']]
    principals = [(e['id'], e) for e in servers]+[(s['id'], None) for s in config.get('saes', [])]
    for index, (principal, endpoint) in enumerate(principals):
        stem = str(index)
        ext = ['basicConstraints=critical,CA:FALSE', 'keyUsage=critical,digitalSignature',
               'extendedKeyUsage=serverAuth,clientAuth' if endpoint else 'extendedKeyUsage=clientAuth']
        if endpoint:
            sans = []
            for name in dict.fromkeys([endpoint['server_name'], endpoint['host']]):
                try:
                    ipaddress.ip_address(name)
                    sans.append('IP:'+name)
                except ValueError:
                    sans.append('DNS:'+name)
            ext.append('subjectAltName='+','.join(sans))
        extfile = directory/(stem+'.ext')
        extfile.write_text('\n'.join(ext)+'\n')
        run_openssl('req', '-new', *key_args, '-noenc', '-keyout', directory/(stem+'.key'),
                    '-out', directory/(stem+'.csr'), '-subj', '/CN='+principal)
        run_openssl('x509', '-req', '-in', directory/(stem+'.csr'), '-CA', directory/'ca.crt',
                    '-CAkey', directory/'ca.key', '-set_serial', index+1, '-days', days,
                    '-extfile', extfile, *(('-sha256',) if profile == 'classical' else ()),
                    '-out', directory/(stem+'.crt'))
        manifest[principal] = stem
    (directory/'identities.json').write_text(json.dumps(manifest, indent=2)+'\n')
    return manifest


def script(path, text):
    path.write_text(text)
    path.chmod(0o700)


def prepare(config, destination, days=30):
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError('certificate lifetime must be 1 to 365 days')
    if 'deployment' in config:
        raise ValueError('prepare requires the full operator topology, not an assigned bundle')
    profile = config.get('tls_profile', 'pqc')
    destination = Path(destination).resolve()
    source = Path(__file__).resolve().parents[1]
    if destination.is_relative_to(source):
        raise ValueError('bundle output must be outside the distributed_qkdn source package')
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    old_mask = os.umask(0o077)  # Offline provisioning command, before any threads.
    try:
        authority = destination/'authority'
        manifest = provision(authority, config, days)
        source = Path(__file__).resolve().parents[1]
        roles = [('manager', config['controller']['id'])]+[('node', n['id']) for n in config['nodes']]+[('sae', s['id']) for s in config.get('saes', [])]
        result = []
        for role, principal in roles:
            name = role+'-'+principal
            bundle = destination/'bundles'/name
            bundle.mkdir(parents=True, mode=0o700)
            for path in source.rglob('*'):
                relative = path.relative_to(source)
                if any(p in ('.state', '__pycache__') for p in relative.parts) or not path.is_file():
                    continue
                if path.suffix not in ('.py', '.cnf', '.html', '.css', '.js'):
                    continue
                target = bundle/'app'/'distributed_qkdn'/relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
            pki = bundle/'pki'
            pki.mkdir(mode=0o700)
            for path in [authority/'ca.crt', authority/'identities.json', *authority.glob('[0-9]*.crt'), authority/(manifest[principal]+'.key')]:
                shutil.copyfile(path, pki/path.name)
                (pki/path.name).chmod(0o600)
            assigned = copy.deepcopy(config)
            assigned['pki'] = 'pki'
            assigned['deployment'] = {'role': role, 'id': principal}
            if role != 'manager':
                assigned['dashboard'] = {**assigned.get('dashboard', {}), 'enabled': False}
            (bundle/'deployment.json').write_text(json.dumps(assigned, indent=2)+'\n')
            openssl_config = 'openssl_classical.cnf' if profile == 'classical' else 'openssl.cnf'
            (bundle/'openssl.cnf').write_text((source/'config'/openssl_config).read_text())
            script(bundle/'run.sh', '''#!/usr/bin/env bash
set -euo pipefail
bundle_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export OPENSSL_CONF="$bundle_root/openssl.cnf"
export PYTHONPATH="$bundle_root/app${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUNBUFFERED=1
exec "${QKDN_PYTHON:-python}" -m distributed_qkdn.deployment run --bundle "$bundle_root" "$@"
''')
            if role == 'manager':
                script(bundle/'admin.sh', (bundle/'run.sh').read_text().replace('deployment run --bundle', 'deployment admin --bundle'))
            script(bundle/'check.sh', '''#!/usr/bin/env bash
set -euo pipefail
bundle_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export OPENSSL_CONF="$bundle_root/openssl.cnf"
export PYTHONPATH="$bundle_root/app${PYTHONPATH:+:$PYTHONPATH}"
exec "${QKDN_PYTHON:-python}" -m distributed_qkdn.deployment check --bundle "$bundle_root" "$@"
''')
            script(bundle/'service.sh', '''#!/usr/bin/env bash
set -euo pipefail
bundle_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export OPENSSL_CONF="$bundle_root/openssl.cnf"
export PYTHONPATH="$bundle_root/app${PYTHONPATH:+:$PYTHONPATH}"
exec "${QKDN_PYTHON:-python}" -m distributed_qkdn.deployment service --bundle "$bundle_root" "$@"
''')
            usage = ('bash admin.sh status' if role == 'manager' else 'bash run.sh status --peer-sae '+next(iter(next(s['peers'] for s in config.get('saes', []) if s['id'] == principal)), 'PEER_ID') if role == 'sae' else 'bash check.sh --network')
            (bundle/'README.txt').write_text(f'''QKDN deployment: {role} {principal}
Activate a Python 3.10 environment with OpenSSL 3.5 or newer first.
TLS profile: {profile}.
Run bash check.sh. Manager/nodes: bash run.sh. SAE clients require an operation.
Role-specific command: {usage}
Run bash check.sh --network after peers start.
Persistent runtime data: state/ (or set QKDN_STATE_DIR).
Set QKDN_PYTHON to an absolute Python executable when needed.
./service.sh --output qkdn.service emits a systemd USER unit; it does not install it.
This bundle contains only its own private key. Never copy authority/ to a server.
''')
            archive = destination/(name+'.tar.gz')
            def normalize(info):
                info.uid = info.gid = 0
                info.uname = info.gname = ''
                return info
            with tarfile.open(archive, 'w:gz') as tar:
                tar.add(bundle, arcname=name, filter=normalize)
            archive.chmod(0o600)
            result.append({'role': role, 'id': principal, 'bundle': str(bundle), 'archive': str(archive)})
        def loopback(host):
            try:
                return ipaddress.ip_address(host).is_loopback
            except ValueError:
                return host.lower() == 'localhost'
        summary = {'certificate_days': days, 'deployments': result,
                   'loopback_endpoints': [e['id'] for e in [config['controller'], *config['nodes']] if loopback(e['host'])]}
        (destination/'manifest.json').write_text(json.dumps(summary, indent=2)+'\n')
        return summary
    finally:
        os.umask(old_mask)
