"""Fresh ETSI key per AES-GCM message; blocking sockets, threads, no retries."""
import base64
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import threading
import time
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from distributed_qkdn.common.security.tls import TLSIdentity
from distributed_qkdn.common.transport import Client, Server
from distributed_qkdn.utils.haproxy import Proxy
from distributed_qkdn.common.failures import KEY_FAILURE_CODES


def aad(message):
    return json.dumps({k: message[k] for k in ('id', 'sender', 'receiver', 'key_ID')},
                      sort_keys=True, separators=(',', ':')).encode()


class KeyDeliveryError(ValueError):
    """A failed or ambiguous ETSI allocation/retrieval; never automatically retried."""
    def __init__(self, message, code='key_delivery_unclassified'):
        super().__init__(message)
        self.code = code if isinstance(code, str) and code in KEY_FAILURE_CODES else 'key_delivery_unclassified'


class DockerKeys:
    def __init__(self, config):
        self.config = config
        self.profile = lambda name, seconds: None

    transport_label = "docker"

    def _exchange(self, operation, ident=None):
        c = self.config
        args = ['docker', 'compose', '-f', c['compose'], 'run', '--rm', '-T', c['sae_service'],
                operation, '--peer-sae', c['peer_sae']]
        if ident is not None:
            args += ['--key-id', ident]
        started = time.perf_counter()
        response = subprocess.run(args, capture_output=True, text=True, timeout=60)
        wall = time.perf_counter()-started
        data = json.loads(response.stdout)
        if response.returncode:
            data['_command_failed'] = True
        return data, wall

    def request(self, operation, ident=None):
        try:
            data, wall = self._exchange(operation, ident)
            self.profile(self.transport_label+'_'+operation+'_command', wall)
            timing = data.get('timing', {})
            timing = timing if isinstance(timing, dict) else {}
            request_time = timing.get('request_response_seconds')
            setup_time = timing.get('connection_setup_seconds')
            valid_request_time = type(request_time) in (int, float) and math.isfinite(request_time) and 0 <= request_time <= wall
            if valid_request_time:
                self.profile('sae_'+operation+'_request_response', request_time)
            if type(setup_time) in (int, float) and math.isfinite(setup_time) and 0 <= setup_time <= wall:
                self.profile('sae_'+operation+'_connection_setup', setup_time)
            identity_time, https_time = timing.get('identity_seconds'), timing.get('https_request_seconds')
            if (all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in (identity_time, https_time))
                    and identity_time+https_time <= wall):
                self.profile('sae_'+operation+'_identity', identity_time)
                self.profile('sae_'+operation+'_https', https_time)
                self.profile(self.transport_label+'_'+operation+'_residual', wall-identity_time-https_time)
            proof = data['tls']
            if (proof['version'] != 'TLSv1.3'
                    or proof['group'] != 'X25519MLKEM768' or proof['peer_signature'] != 'ML-DSA-65'
                    or proof['local_signature'] != 'ML-DSA-65'):
                raise ValueError('key service rejected request')
            if data.get('_command_failed') or data['status'] != 200:
                code = data.get('result', {}).get('code')
                if not isinstance(code, str) or code not in KEY_FAILURE_CODES:
                    code = 'key_service_rejected'
                raise KeyDeliveryError('Key service rejected request; no automatic retry.', code)
            keys = data['result']['keys']
            if len(keys) != 1: raise ValueError('unexpected batch')
            key_id, key = keys[0]['key_ID'], base64.b64decode(keys[0]['key'], validate=True)
            uuid.UUID(key_id)
            if len(key) != 32 or (ident is not None and ident != key_id):
                raise ValueError('invalid key')
            if valid_request_time:
                self.profile('sae_'+operation+'_key_delivery', request_time)
            return key_id, key
        except KeyDeliveryError:
            raise
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
            raise KeyDeliveryError('Key delivery failed or is uncertain; no automatic retry.', 'key_response_invalid_or_unreadable') from None


class ChatParty:
    def __init__(self, bundle, notify=lambda text: None, keys=None):
        self.root = Path(bundle).resolve()
        self.config = json.loads((self.root/'chat.json').read_text())
        c = self.config
        self.name, self.peer = c['own']['id'], c['peer']['id']
        self.notify = notify
        self.profile = lambda name, seconds: None
        if keys is not None:
            self.keys = keys
        elif os.environ.get('QKDN_SAE_MODE') == 'persistent':
            from .persistent import PersistentDockerKeys
            self.keys = PersistentDockerKeys(c)
        else:
            self.keys = DockerKeys(c)
        peers = {self.peer: self.root/'peer.crt'}
        def identity(server):
            return TLSIdentity(self.root/'identity.crt', self.root/'identity.key', self.root/'ca.crt', peers, server)
        self.identity = identity(False)
        self.server = Server(identity(True), self.receive)
        self.proxy = Proxy('/usr/sbin/haproxy', c['own'], self.root/'state')
        self.lock = threading.Lock()
        state = self.root/'state'
        state.mkdir(mode=0o700, exist_ok=True)
        path = state/'chat.sqlite3'
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS used (direction TEXT, key_id TEXT, PRIMARY KEY(direction,key_id))')

    def claim(self, direction, ident):
        with self.lock, self.db:
            try:
                self.db.execute('INSERT INTO used VALUES (?,?)', (direction, ident))
            except sqlite3.IntegrityError:
                raise ValueError('message key already used') from None

    def start(self):
        try:
            getattr(self.keys, 'start', lambda: None)()
            self.server.start(self.config['own']['backend_port'])
            self.proxy.start()
        except BaseException:
            self.close()
            raise

    def receive(self, caller, request):
        if caller != self.peer or request['dst'] != self.name or request['rp'] != 'chat':
            raise PermissionError('wrong chat identity')
        if request['op'] == 'ping': return {'ready': True}
        m = request['payload']
        if request['op'] != 'message' or not isinstance(m, dict) or set(m) != {'id','sender','receiver','key_ID','nonce','ciphertext'}:
            raise ValueError('invalid message')
        if any(not isinstance(v, str) for v in m.values()) or m['sender'] != caller or m['receiver'] != self.name:
            raise ValueError('invalid message routing')
        uuid.UUID(m['id']); uuid.UUID(m['key_ID'])
        nonce = base64.b64decode(m['nonce'], validate=True)
        ciphertext = base64.b64decode(m['ciphertext'], validate=True)
        if len(nonce) != 12 or not 17 <= len(ciphertext) <= 4112:
            raise ValueError('invalid encrypted message size')
        self.claim('receive', m['key_ID'])
        _, key = self.keys.request('retrieve', m['key_ID'])
        started = time.perf_counter()
        try:
            text = AESGCM(key).decrypt(nonce, ciphertext, aad(m)).decode('utf8')
        except Exception:
            raise ValueError('message authentication failed; key unavailable for retry') from None
        self.profile('receiver_decrypt', time.perf_counter()-started)
        self.notify(text)
        return {'received': m['id']}

    def send(self, text):
        if not isinstance(text, str) or not 1 <= len(text.encode()) <= 4096:
            raise ValueError('message must contain 1–4096 UTF-8 bytes')
        client = Client(self.name, self.identity, self.config['peer'], timeout=25)
        try:
            started = time.perf_counter()
            client.request(self.peer, 'chat', 'ping', {})
            self.profile('sender_peer_probe', time.perf_counter()-started)
            client.shutdown()
            ident, key = self.keys.request('get')
            self.claim('send', ident)
            client = Client(self.name, self.identity, self.config['peer'], timeout=25)
            started = time.perf_counter()
            m = {'id': str(uuid.uuid4()), 'sender': self.name, 'receiver': self.peer, 'key_ID': ident}
            nonce = os.urandom(12)
            m['nonce'] = base64.b64encode(nonce).decode()
            m['ciphertext'] = base64.b64encode(AESGCM(key).encrypt(nonce, text.encode(), aad(m))).decode()
            self.profile('sender_encrypt', time.perf_counter()-started)
            started = time.perf_counter()
            result = client.request(self.peer, 'chat', 'message', m)
            self.profile('sender_peer_delivery_and_ack', time.perf_counter()-started)
            if result != {'received': m['id']}: raise ValueError('invalid delivery acknowledgment')
            return client.last_handshake
        finally:
            client.shutdown()

    def close(self):
        self.proxy.close()
        self.server.close()
        getattr(self.keys, 'close', lambda: None)()
        self.db.close()
