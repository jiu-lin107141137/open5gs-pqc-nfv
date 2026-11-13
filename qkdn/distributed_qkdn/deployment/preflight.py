"""Local prerequisites and optional authenticated network probes; never consume keys."""
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess

from distributed_qkdn.common.security.identity import identity
from distributed_qkdn.common.transport import Client
from distributed_qkdn.config import load


def assigned(bundle):
    root = Path(bundle).resolve()
    config = load(root/'deployment.json')
    if 'deployment' not in config:
        raise ValueError('bundle requires an assigned deployment identity')
    return root, config, config['deployment']


def check(bundle, network=False):
    root, config, own = assigned(bundle)
    if not os.environ.get('OPENSSL_CONF'):
        raise ValueError('set OPENSSL_CONF before starting Python, or use check.sh/run.sh')
    if ssl.OPENSSL_VERSION_INFO < (3, 5):
        raise ValueError('Python must be linked to OpenSSL 3.5 or newer for the required PQC TLS policy')
    if own['role'] != 'sae' and not shutil.which(config['haproxy']):
        raise ValueError('configured HAProxy executable is unavailable')
    pki = Path(config['pki'])
    manifest = json.loads((pki/'identities.json').read_text())
    private_files = {p.name for p in pki.glob('*.key')}
    if private_files != {manifest[own['id']]+'.key'}:
        raise ValueError('bundle must contain exactly its assigned private key and no CA/peer private keys')
    if os.name == 'posix' and (pki/(manifest[own['id']]+'.key')).stat().st_mode & 0o077:
        raise ValueError('private key permissions must exclude group/other access')
    for cert in [pki/'ca.crt', *[pki/(stem+'.crt') for stem in manifest.values()]]:
        subprocess.run(['openssl', 'x509', '-in', str(cert), '-checkend', '0', '-noout'],
                       check=True, capture_output=True, timeout=10)
        if cert.name != 'ca.crt':
            subprocess.run(['openssl', 'verify', '-CAfile', str(pki/'ca.crt'), str(cert)],
                           check=True, capture_output=True, timeout=10)
    endpoints = [config['controller'], *config['nodes']]
    for endpoint in endpoints:
        name = endpoint['server_name']
        import ipaddress
        try:
            ipaddress.ip_address(name)
            option = '-verify_ip'
        except ValueError:
            option = '-verify_hostname'
        subprocess.run(['openssl', 'verify', '-CAfile', str(pki/'ca.crt'), option, name,
                        str(pki/(manifest[endpoint['id']]+'.crt'))], check=True, capture_output=True, timeout=10)
    target = next((n for n in config['nodes'] if n['id'] == next((s['node'] for s in config.get('saes', []) if s['id'] == own['id']), None)), None)
    tls = identity(config, own['id'], False, [target['id']] if own['role'] == 'sae' else None)
    result = {'role': own['role'], 'id': own['id'], 'python_tls': ssl.OPENSSL_VERSION,
              'local_checks': 'passed', 'network': []}
    if not network:
        return result
    if own['role'] == 'sae':
        from distributed_qkdn.clients.sae.client import request
        from urllib.parse import quote
        sae = next(s for s in config['saes'] if s['id'] == own['id'])
        for peer in sae['peers']:
            status, _, evidence = request(tls, target, 'GET', '/api/v1/keys/'+quote(peer, safe='')+'/status')
            if status != 200:
                raise ValueError('SAE status probe failed')
            result['network'].append({'peer': target['id'], 'tls': evidence, 'status': status})
        return result
    if own['role'] == 'manager':
        probes = [(e, 'status') for e in endpoints]
    else:
        adjacent = {link['rx'] if link['tx'] == own['id'] else link['tx'] for link in config['links'] if own['id'] in (link['tx'], link['rx'])}
        probes = [(config['controller'], 'probe')]+[(e, 'ping') for e in config['nodes'] if e['id'] in adjacent]
    for endpoint, operation in probes:
        client = Client(own['id'], tls, endpoint)
        try:
            client.request(endpoint['id'], 'deployment', operation, {})
            result['network'].append({'peer': endpoint['id'], 'tls': client.last_handshake})
        finally:
            client.shutdown()
    return result
