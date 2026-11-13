"""Persistent single-identity SAE process over private, bounded stdin/stdout IPC."""
import json
import sys
import time
from urllib.parse import quote

from distributed_qkdn.common.security.identity import identity
from .client import request


def run(config, sae_id, peer_sae, incoming=None, outgoing=None):
    incoming = incoming or sys.stdin.buffer
    outgoing = outgoing or sys.stdout
    sae = next(s for s in config['saes'] if s['id'] == sae_id)
    if peer_sae not in sae['peers']:
        raise ValueError('unauthorized peer')
    endpoint = next(n for n in config['nodes'] if n['id'] == sae['node'])
    tls = identity(config, sae_id, False, [endpoint['id']])
    def emit(value):
        outgoing.write(json.dumps(value, allow_nan=False)+'\n')
        outgoing.flush()
    emit({'ready': True, 'v': 1})
    while True:
        line = incoming.readline(4097)
        if not line: return
        ident = None
        try:
            if len(line) > 4096 or not line.endswith(b'\n'):
                raise ValueError('invalid worker frame')
            item = json.loads(line)
            ident = item['id']
            if not isinstance(ident, str) or not 1 <= len(ident) <= 64:
                raise ValueError('invalid correlation ID')
            op = item['op']
            if op == 'get' and set(item) == {'id', 'op'}:
                operation, payload = 'enc_keys', {'number': 1, 'size': 256}
            elif (op == 'retrieve' and set(item) == {'id', 'op', 'key_id'}
                  and isinstance(item['key_id'], str) and 1 <= len(item['key_id']) <= 128):
                operation, payload = 'dec_keys', {'key_IDs': [{'key_ID': item['key_id']}]}
            else:
                raise ValueError('invalid worker operation')
            timing = {}
            started = time.perf_counter()
            status, result, proof = request(tls, endpoint, 'POST',
                '/api/v1/keys/'+quote(peer_sae, safe='')+'/'+operation, payload, timing=timing)
            timing.update(identity_seconds=0, https_request_seconds=time.perf_counter()-started)
            emit({'id': ident, 'status': status, 'result': result, 'tls': proof, 'timing': timing})
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, RecursionError):
            emit({'id': ident, 'worker_error': 'request_failed_or_uncertain'})
            # A malformed/ambiguous request must not be continued or retried.
            return
