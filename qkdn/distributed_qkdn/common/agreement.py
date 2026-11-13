"""Durable, versioned link agreements. Interrupted updates block new rounds.

The controller retries the same journaled proposal, rather than inventing a new
version after an uncertain RPC. Endpoint activation is gated until release.
"""
import hashlib
import json
import os
from pathlib import Path
import uuid

from distributed_qkdn.config.quantum import parameters


def digest(p):
    return hashlib.sha256(json.dumps(p, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix('.tmp')
    fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def initial(link):
    # Keep existing run-link behavior: initial configured links are established.
    return {'version': 1, 'parameters': parameters(link.get('bb84', {})),
            'mode': 'running', 'transaction': None, 'pending': None, 'blocked': False}


