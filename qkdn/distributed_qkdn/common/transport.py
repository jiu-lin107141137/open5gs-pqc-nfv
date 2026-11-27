"""Bounded blocking TLS RPC with one worker thread per admitted connection.

Requests are never automatically retried: a disconnect may leave an uncertain
outcome. Sessions are scoped to a TLS connection; callers create a new session
when reconnecting. Durable mutation deduplication belongs to the later KM stage.
"""
import json
import socket
import struct
import threading
import time
import uuid

MAX_FRAME = 262144


def encode(value):
    raw = json.dumps(value, allow_nan=False, separators=(',', ':')).encode()
    if not 0 < len(raw) <= MAX_FRAME:
        raise ValueError('frame exceeds bound')
    return struct.pack('!I', len(raw)) + raw


def response_frame(response):
    """Encode an RPC response; an oversized result becomes a bounded error
    reply instead of a silent close (the caller used to see only
    'connection closed', 2026-11-27 manager status)."""
    try:
        return encode(response)
    except ValueError:
        return encode({'id': response['id'], 'ok': False, 'error': 'response_too_large'})


def unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate JSON member')
        value[key] = item
    return value


def receive(connection, timeout=5):
    deadline = time.monotonic() + timeout
    def exact(size):
        parts = bytearray()
        while len(parts) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('frame deadline exceeded')
            connection.settimeout(remaining)
            data = connection.recv(size - len(parts))
            if not data:
                raise ConnectionError('connection closed')
            parts.extend(data)
        return parts
    size = struct.unpack('!I', exact(4))[0]
    if not 0 < size <= MAX_FRAME:
        raise ValueError('invalid frame size')
    def reject(value):
        raise ValueError('nonfinite JSON')
    value = json.loads(exact(size), object_pairs_hook=unique, parse_constant=reject)
    if not isinstance(value, dict):
        raise ValueError('object required')
    return value


class SocketEvidence:
    """Adapt a blocking SSLSocket to the existing TLS policy verifier."""
    def __init__(self, connection):
        self.connection = connection

    def get_extra_info(self, name):
        if name == 'ssl_object':
            return self.connection
        return None


class Client:
    def __init__(self, principal, identity, endpoint, timeout=5):
        self.principal, self.identity, self.endpoint = principal, identity, endpoint
        self.timeout = timeout
        self.connection = None
        self.last_handshake = None
        self.sequence = 0
        self.session = uuid.uuid4().hex
        self.lock = threading.Lock()

    def request(self, destination, reference_point, operation, payload):
        with self.lock:
            try:
                if self.connection is None:
                    raw = socket.create_connection((self.endpoint['host'], self.endpoint['port']), timeout=self.timeout)
                    try:
                        self.connection = self.identity.context.wrap_socket(raw, server_hostname=self.endpoint['server_name'])
                    except BaseException:
                        raw.close()
                        raise
                    self.last_handshake = self.identity.verify(SocketEvidence(self.connection))
                    if self.last_handshake['peer'] != self.endpoint['id']:
                        raise PermissionError('wrong destination identity')
                    self.session, self.sequence = uuid.uuid4().hex, 0
                request = {'v': 1, 'session': self.session, 'seq': self.sequence,
                           'id': uuid.uuid4().hex, 'src': self.principal, 'dst': destination,
                           'rp': reference_point, 'op': operation, 'payload': payload}
                self.connection.settimeout(self.timeout)
                self.connection.sendall(encode(request))
                response = receive(self.connection, self.timeout)
                if response.get('id') != request['id'] or type(response.get('ok')) is not bool:
                    raise ValueError('invalid response')
                self.sequence += 1
                if not response['ok']:
                    raise RuntimeError(response.get('error', 'remote_error'))
                return response['result']
            except BaseException:
                self.shutdown()
                raise

    def shutdown(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None


class Server:
    def __init__(self, identity, handler):
        self.identity, self.handler = identity, handler
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.clients = set()
        self.workers = set()
        self.admission = threading.BoundedSemaphore(128)
        self.listener = None
        self.thread = None

    def start(self, port):
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(('127.0.0.1', port))
        self.listener.listen(128)
        self.listener.settimeout(.2)
        self.thread = threading.Thread(target=self.accept, name='rpc-accept')
        self.thread.start()

    def accept(self):
        while not self.stopped.is_set():
            try:
                raw, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self.admission.acquire(blocking=False):
                raw.close()
                continue
            worker = threading.Thread(target=self.serve, args=(raw,), name='rpc-client')
            with self.lock:
                self.clients.add(raw)
                self.workers.add(worker)
            worker.start()

    def serve(self, raw):
        connection = raw
        try:
            raw.settimeout(5)
            connection = self.identity.context.wrap_socket(raw, server_side=True, do_handshake_on_connect=False)
            with self.lock:
                self.clients.discard(raw)
                self.clients.add(connection)
            connection.do_handshake()
            principal = self.identity.verify(SocketEvidence(connection))['peer']
            session, sequence = None, 0
            while not self.stopped.is_set():
                request = receive(connection)
                if set(request) != {'v', 'session', 'seq', 'id', 'src', 'dst', 'rp', 'op', 'payload'}:
                    raise ValueError('invalid envelope')
                if type(request['v']) is not int or request['v'] != 1 or request['src'] != principal:
                    raise ValueError('identity/version mismatch')
                if any(not isinstance(request[k], str) or not 0 < len(request[k]) <= 256
                       for k in ('session', 'id', 'src', 'dst', 'rp', 'op')):
                    raise ValueError('invalid identifiers')
                if session is None:
                    session = request['session']
                if request['session'] != session or type(request['seq']) is not int or request['seq'] != sequence:
                    raise ValueError('sequence conflict')
                try:
                    result = self.handler(principal, request)
                    response = {'id': request['id'], 'ok': True, 'result': result}
                except (ValueError, PermissionError, NotImplementedError):
                    response = {'id': request['id'], 'ok': False, 'error': 'request_rejected'}
                sequence += 1
                frame = response_frame(response)
                connection.settimeout(5)
                connection.sendall(frame)
        except (OSError, ValueError, RuntimeError, RecursionError):
            # Never log key-bearing requests or private protocol data.
            pass
        finally:
            connection.close()
            raw.close()
            with self.lock:
                self.clients.discard(raw)
                self.clients.discard(connection)
                self.workers.discard(threading.current_thread())
            self.admission.release()

    def close(self):
        self.stopped.set()
        if self.listener:
            self.listener.close()
        if self.thread:
            self.thread.join(timeout=2)
        with self.lock:
            clients, workers = list(self.clients), list(self.workers)
        for connection in clients:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        for worker in workers:
            worker.join(timeout=6)
