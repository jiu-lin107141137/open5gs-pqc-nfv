"""Certificate-bound deployment identities."""
import json
from pathlib import Path
from .tls import TLSIdentity

def identity(config, principal, server, allowed_peers=None):
    deployment = config.get('deployment')
    if deployment and principal != deployment['id']:
        raise ValueError('this bundle may use only its assigned identity')
    pki = Path(config['pki'])
    manifest = json.loads((pki / 'identities.json').read_text())
    names = [config['controller']['id'], *[n['id'] for n in config['nodes']]]
    names = names if allowed_peers is None else allowed_peers
    peers = {name: pki / (manifest[name] + '.crt') for name in names}
    stem = manifest[principal]
    return TLSIdentity(pki / (stem + '.crt'), pki / (stem + '.key'), pki / 'ca.crt', peers, server,
                       config.get('tls_profile', 'pqc'))


