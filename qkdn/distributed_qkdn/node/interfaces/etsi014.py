"""Bounded synchronous ETSI GS QKD 014 HTTPS profile; one request per connection."""
import datetime
import hashlib
import json
import sys
import sqlite3
import threading
import time
import re
import uuid
from collections import deque
from urllib.parse import parse_qs, unquote, urlsplit

from distributed_qkdn.node.km.delivery import DeliveryError
from distributed_qkdn.common.transport import Server, SocketEvidence, unique


from distributed_qkdn.common.http import read_http, reject


def utc(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def fingerprint(master, key_id):
    """Same value the Open5GS SBI client logs: SHA-256('<master SAE>|<key_ID>')[:12 bytes]."""
    return hashlib.sha256(f'{master}|{key_id}'.encode()).hexdigest()[:24]


def audit_record(node, caller, operation, status, audit, result, error, started):
    """One safe JSON line per ETSI request: identifiers and outcome only.

    Never includes key material, base64 values, request/response bodies or
    exception text. key_IDs are public (sent in clear as the TLS PSK identity)."""
    peer = audit.get('peer')
    record = {'utc': utc(time.time()), 'component': 'kme', 'event': 'etsi014', 'node': node,
              'caller': caller, 'peer': peer, 'operation': operation, 'status': status,
              'latency_ms': round((time.monotonic()-started)*1000, 3)}
    master = caller if operation == 'enc_keys' else peer
    keys = []
    if status == 200 and operation in ('enc_keys', 'dec_keys'):
        for item in result.get('keys', []):
            expires = item.get('key_ID_extension', {}).get('expires')
            keys.append({'key_ID': item['key_ID'], 'fingerprint': fingerprint(master, item['key_ID']),
                         'expires': utc(expires) if isinstance(expires, (int, float)) else None})
    elif operation == 'dec_keys':
        keys = [{'key_ID': i, 'fingerprint': fingerprint(master, i)} for i in audit.get('key_IDs', [])]
    if keys:
        record['keys'] = keys
    if status == 200:
        record['reason'] = 'ok'
    elif isinstance(error, DeliveryError):
        record['code'], record['reason'] = error.code, error.reason or error.code
    else:
        record['reason'] = {400: 'invalid_request', 503: 'service_unavailable'}.get(status, 'rejected')
    return record


class ETSIServer(Server):
    def __init__(self, identity, ksa):
        super().__init__(identity, None)
        self.ksa = ksa
        self.metrics_lock = threading.Lock()
        self.counts = {}
        self.recent = deque(maxlen=40)

    def metrics(self):
        with self.metrics_lock:
            return {'counts': {k: dict(v) for k, v in self.counts.items()}, 'recent': list(self.recent)}

    def dispatch(self, caller, method, target, body, audit=None):
        audit = {} if audit is None else audit
        path = urlsplit(target)
        parts = path.path.split('/')
        if path.scheme or path.netloc or path.fragment or len(parts) != 6 or parts[:4] != ['', 'api', 'v1', 'keys']:
            raise ValueError('invalid resource')
        if re.search(r'%(?![0-9a-fA-F]{2})', parts[4]):
            raise ValueError('invalid URL encoding')
        other, operation = unquote(parts[4], errors='strict'), parts[5]
        if not other or len(other)>128:
            raise ValueError('invalid SAE ID')
        if re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', other):
            audit['peer'] = other
        if method not in ('GET', 'POST'):
            raise ValueError('unsupported method')
        if method == 'POST':
            if path.query:
                raise ValueError('POST query unsupported')
            data = json.loads(body.decode('utf-8'), object_pairs_hook=unique, parse_constant=reject)
            if not isinstance(data, dict):
                raise ValueError('object required')
        else:
            if body:
                raise ValueError('GET body unsupported')
            query = parse_qs(path.query, keep_blank_values=True, strict_parsing=True) if path.query else {}
            if any(len(v) != 1 for v in query.values()):
                raise ValueError('duplicate query')
            data = {k: v[0] for k, v in query.items()}
        if operation == 'status' and method == 'GET' and not data:
            return self.ksa.delivery.status(caller, other)
        if operation == 'enc_keys':
            if set(data) - {'number', 'size', 'additional_slave_SAE_IDs', 'extension_mandatory', 'extension_optional'}:
                raise ValueError('unknown request field')
            for field in ('additional_slave_SAE_IDs', 'extension_mandatory', 'extension_optional'):
                if field in data and (method != 'POST' or not isinstance(data[field], list)):
                    raise ValueError('invalid extension')
            for field in ('extension_mandatory', 'extension_optional'):
                if any(not isinstance(item, dict) for item in data.get(field, [])):
                    raise ValueError('extension objects required')
            if any(not isinstance(item,str) or not item or len(item)>128 for item in data.get('additional_slave_SAE_IDs', [])):
                raise ValueError('invalid additional SAE IDs')
            if data.get('extension_mandatory'):
                raise DeliveryError(400, 'not all extension_mandatory parameters are supported')
            if data.get('additional_slave_SAE_IDs'):
                raise DeliveryError(400, 'key multicast is unsupported')
            number, size = data.get('number', 1), data.get('size', 256)
            if method == 'GET':
                if any(not re.fullmatch(r'[0-9]+', str(v)) for v in (number,size)):
                    raise ValueError('integer query required')
                number, size = int(number), int(size)
            if type(size) is int and size%8:
                raise DeliveryError(400, 'size shall be a multiple of 8')
            return self.ksa.get_keys(caller, other, number, size)
        if operation == 'dec_keys':
            if method == 'GET':
                if set(data) != {'key_ID'}:
                    raise ValueError('key_ID required')
                ids = [data['key_ID']]
            else:
                if (set(data)-{'key_IDs','key_IDs_extension'} or 'key_IDs' not in data
                    or ('key_IDs_extension' in data and not isinstance(data['key_IDs_extension'],dict))
                    or not isinstance(data['key_IDs'], list)
                    or any(not isinstance(i, dict) or 'key_ID' not in i or set(i)-{'key_ID','key_ID_extension'}
                           or ('key_ID_extension' in i and not isinstance(i['key_ID_extension'],dict)) for i in data['key_IDs'])):
                    raise ValueError('key_IDs required')
                ids = [item['key_ID'] for item in data['key_IDs']]
            for ident in ids:
                if not isinstance(ident,str) or str(uuid.UUID(ident)) != ident.lower():
                    raise ValueError('UUID required')
            audit['key_IDs'] = ids
            return self.ksa.retrieve_keys(caller, other, ids)
        raise ValueError('invalid resource or method')

    def serve(self, raw):
        connection = raw
        try:
            raw.settimeout(5)
            connection = self.identity.context.wrap_socket(raw, server_side=True, do_handshake_on_connect=False)
            with self.lock:
                self.clients.discard(raw)
                self.clients.add(connection)
            connection.do_handshake()
            caller = self.identity.verify(SocketEvidence(connection))['peer']
            operation, audit, error, started = 'invalid', {}, None, time.monotonic()
            try:
                start, fields, body = read_http(connection)
                method, target, version = start.split(' ')
                if version != 'HTTP/1.1' or not fields.get('host'):
                    raise ValueError('Host required')
                if method == 'POST' and fields.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
                    raise ValueError('JSON content type required')
                candidate = urlsplit(target).path.rsplit('/', 1)[-1]
                operation = candidate if candidate in ('status', 'enc_keys', 'dec_keys') else 'invalid'
                result, status = self.dispatch(caller, method, target, body, audit), 200
            except DeliveryError as failure:
                error = failure
                status, result = failure.status, {'message': failure.message, 'code': failure.code}
            except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
                status, result = 400, {'message': 'invalid request'}
            except (OSError, RuntimeError, sqlite3.Error):
                status, result = 503, {'message': 'service unavailable; request outcome may be uncertain',
                                       'code': 'key_service_unavailable_or_uncertain'}
            with self.metrics_lock:
                item = self.counts.setdefault(operation, {'requests': 0, 'successes': 0, 'keys': 0})
                count = len(result.get('keys', [])) if status == 200 else 0
                item['requests'] += 1
                item['successes'] += int(status == 200)
                item['keys'] += count
                self.recent.append({'time': time.time(), 'caller': caller, 'operation': operation, 'status': status, 'keys': count})
            try:
                node = getattr(getattr(self.ksa, 'delivery', None), 'node', None)
                print(json.dumps(audit_record(node, caller, operation, status, audit, result, error, started),
                                 allow_nan=False), file=sys.stdout, flush=True)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass  # auditing must never change the API outcome
            response = json.dumps(result, allow_nan=False).encode()
            reason = {200: 'OK', 400: 'Bad Request', 401: 'Unauthorized', 503: 'Service Unavailable'}[status]
            connection.settimeout(5)
            connection.sendall((f'HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n'
                f'Content-Length: {len(response)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n').encode()+response)
        except (OSError, ValueError, RuntimeError):
            pass  # Never log key-bearing HTTP messages.
        finally:
            connection.close()
            raw.close()
            with self.lock:
                self.clients.discard(raw)
                self.clients.discard(connection)
                self.workers.discard(threading.current_thread())
            self.admission.release()


