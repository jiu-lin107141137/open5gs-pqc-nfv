"""Generate disposable ML-DSA test PKI. Never overwrite existing material."""
import json
import os
import subprocess
from pathlib import Path


def generate(directory: Path, principals) -> None:
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    old_mask = os.umask(0o077)
    def run(*args):
        subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True, timeout=30)
    try:
        run("req", "-x509", "-newkey", "ML-DSA-65", "-noenc", "-keyout", directory/"ca.key",
            "-out", directory/"ca.crt", "-days", "2", "-subj", "/CN=QKDN temporary test CA",
            "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        manifest = {}
        for i, name in enumerate(["gateway", *principals]):
            if name in manifest:
                raise ValueError("duplicate principal")
            stem = str(i)
            ext = directory/(stem+".ext")
            ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                           "extendedKeyUsage=serverAuth,clientAuth\nsubjectAltName=DNS:gateway.local\n")
            run("req", "-new", "-newkey", "ML-DSA-65", "-noenc", "-keyout", directory/(stem+".key"),
                "-out", directory/(stem+".csr"), "-subj", "/CN=qkdn-test-"+stem)
            run("x509", "-req", "-in", directory/(stem+".csr"), "-CA", directory/"ca.crt",
                "-CAkey", directory/"ca.key", "-set_serial", str(i+1), "-days", "2",
                "-extfile", ext, "-out", directory/(stem+".crt"))
            manifest[name] = stem
        (directory/"identities.json").write_text(json.dumps(manifest))
    finally:
        os.umask(old_mask)
