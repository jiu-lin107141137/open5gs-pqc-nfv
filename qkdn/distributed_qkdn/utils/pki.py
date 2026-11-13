"""Add missing disposable SAE identities without replacing the existing test CA."""
import json
import os
from pathlib import Path
import subprocess
import uuid

from distributed_qkdn.common.agreement import save


def add_saes(config):
    directory = Path(config['pki'])
    manifest = json.loads((directory/'identities.json').read_text())
    if not (directory/'ca.key').is_file():
        raise ValueError('test CA private key required to add SAE certificates')
    def run(*args):
        subprocess.run(['openssl', *map(str, args)], check=True, capture_output=True, timeout=30)
    for sae in config.get('saes', []):
        name = sae['id']
        if name in manifest:
            continue
        stem = 'sae-'+uuid.uuid4().hex
        # Private files are created by OpenSSL under a restrictive mask. This CLI
        # runs before service threads exist, so no other thread observes the mask.
        old_mask = os.umask(0o077)
        try:
            ext = directory/(stem+'.ext')
            ext.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n'
                           'extendedKeyUsage=clientAuth\n')
            run('req', '-new', '-newkey', 'ML-DSA-65', '-noenc', '-keyout', directory/(stem+'.key'),
                '-out', directory/(stem+'.csr'), '-subj', '/CN='+name)
            run('x509', '-req', '-in', directory/(stem+'.csr'), '-CA', directory/'ca.crt',
                '-CAkey', directory/'ca.key', '-set_serial', str(uuid.uuid4().int), '-days', '2',
                '-extfile', ext, '-out', directory/(stem+'.crt'))
            manifest[name] = stem
            save(directory/'identities.json', manifest)
        finally:
            os.umask(old_mask)
