"""One private Docker stdin/stdout worker per chat party; fail closed on IPC loss."""
import json
import os
import selectors
import subprocess
import tempfile
import threading
import time
import uuid

from .client import DockerKeys, KeyDeliveryError


class PersistentDockerKeys(DockerKeys):
    transport_label = 'worker'

    def __init__(self, config):
        super().__init__(config)
        self.lock = threading.Lock()
        self.process = None
        self.override = None
        self.name = 'qkdn-sae-worker-'+uuid.uuid4().hex
        self.buffer = b''
        self.closed = False
        self.broken = False

    def _service_override(self):
        return {'logging': {'driver': 'none'}}

    def _read(self, deadline):
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b'\n' not in self.buffer:
                remaining = deadline-time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise TimeoutError('worker response timeout')
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk: raise ValueError('worker disconnected')
                self.buffer += chunk
                if len(self.buffer) > 262144: raise ValueError('worker frame too large')
            line, self.buffer = self.buffer.split(b'\n', 1)
            return json.loads(line)

    def start(self):
        with self.lock:
            if self.closed or self.broken: raise KeyDeliveryError('Worker unavailable; no automatic restart.')
            if self.process is not None: return
            started = time.perf_counter()
            try:
                # Prevent persistent Docker logs from recording key responses.
                self.override = tempfile.NamedTemporaryFile(mode='w', suffix='.json', prefix='qkdn-worker-')
                json.dump({'services': {self.config['sae_service']: self._service_override()}}, self.override)
                self.override.flush()
                args = ['docker', 'compose', '-f', self.config['compose'], '-f', self.override.name,
                        'run', '--rm', '--no-deps', '-T', '--name', self.name,
                        self.config['sae_service'], 'worker', '--peer-sae', self.config['peer_sae']]
                self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.DEVNULL, bufsize=0)
                if self._read(time.monotonic()+60) != {'ready': True, 'v': 1}:
                    raise ValueError('worker not ready')
                self.profile('sae_worker_startup', time.perf_counter()-started)
            except (OSError, ValueError, TypeError):
                self.broken = True
                self._stop()
                raise KeyDeliveryError('Worker startup failed; no automatic retry.') from None

    def _exchange(self, operation, ident=None):
        queued = time.perf_counter()
        with self.lock:
            self.profile('worker_'+operation+'_queue_wait', time.perf_counter()-queued)
            if self.closed or self.broken or self.process is None:
                raise KeyDeliveryError('Worker unavailable; no automatic retry.')
            started = time.perf_counter()
            token = uuid.uuid4().hex
            item = {'id': token, 'op': operation}
            if ident is not None: item['key_id'] = ident
            try:
                packet = (json.dumps(item)+'\n').encode()
                if len(packet) > 4096: raise ValueError('worker request too large')
                self.process.stdin.write(packet)
                data = self._read(time.monotonic()+60)
                if not isinstance(data, dict) or data.get('id') != token or 'worker_error' in data:
                    raise ValueError('worker request outcome uncertain')
                return data, time.perf_counter()-started
            except (OSError, ValueError, TypeError):
                self.broken = True
                self._stop()
                raise KeyDeliveryError('Worker request failed or is uncertain; no automatic retry.') from None

    def _stop(self):
        if self.process is not None:
            process, self.process = self.process, None
            for stream in (process.stdin, process.stdout):
                if stream: stream.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                try: process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait()
            try:
                subprocess.run(['docker', 'rm', '-f', self.name], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self.override:
            self.override.close()
            self.override = None

    def close(self):
        with self.lock:
            self.closed = True
            self._stop()
