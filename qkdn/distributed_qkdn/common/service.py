"""Shared process lifecycle and authenticated RPC infrastructure."""
import datetime
import json
import os
import signal
import threading
import time
import uuid
from pathlib import Path
from distributed_qkdn.common.transport import Client, Server
from distributed_qkdn.common.security.identity import identity
from distributed_qkdn.utils.haproxy import Proxy


class BaseService:
    def __init__(self, config, endpoint, directory):
        self.config, self.endpoint = config, endpoint
        self.principal, self.controller = endpoint['id'], config['controller']['id']
        self.nodes = {n['id']: n for n in config['nodes']}
        self.boot = uuid.uuid4().hex
        self.stopped = threading.Event()
        self.tls_client = identity(config, self.principal, False)
        self.server = Server(identity(config, self.principal, True), self.handle)
        self.proxy = Proxy(config['haproxy'], endpoint, Path(directory) / self.principal)
        self.km, self.etsi = None, None
        self.links = {}

    def handle(self, caller, request):
        if request['dst'] != self.principal:
            raise PermissionError('invalid destination')
        return self.dispatch(caller, request)

    def status(self):
        return {'id': self.principal, 'boot': self.boot, 'stage': 'etsi-delivery',
                'proxy_alive': self.proxy.process is not None and self.proxy.process.poll() is None,
                **self.status_details()}

    def make_client(self, node):
        return Client(self.principal, self.tls_client, self.nodes[node])

    def start_background(self):
        """Role-specific background workers start after listeners are ready."""

    def stop_background(self):
        """Role-specific workers finish while backends are still available."""

    def health_record(self, event, started):
        """Safe lifecycle line for docker logs: identifiers and liveness only."""
        record = {'utc': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
                  'component': 'kme' if self.km else 'manager', 'event': event, 'id': self.principal, 'boot': self.boot,
                  'uptime_s': round(time.monotonic()-started, 1),
                  'proxy_alive': self.proxy.process is not None and self.proxy.process.poll() is None}
        if self.etsi:
            metrics = self.etsi.metrics()['counts']
            record['etsi_requests'] = {op: {k: v for k, v in c.items() if k in ('requests', 'successes')}
                                       for op, c in metrics.items()}
        return record

    def log_health(self, event, started):
        try:
            print(json.dumps(self.health_record(event, started)), flush=True)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass

    def run(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self.stopped.set())
        worker = None
        started = time.monotonic()
        try:
            interval = float(os.environ.get('QKDN_HEALTH_LOG_INTERVAL_S', '60'))
        except ValueError:
            interval = 60.0
        next_health = started + interval
        try:
            self.server.start(self.endpoint['backend_port'])
            if self.etsi:
                self.etsi.start(self.endpoint['etsi_backend_port'])
            self.proxy.start()
            if self.km:
                self.km.control.running = True
                worker = threading.Thread(target=self.heartbeat, name='heartbeat')
                worker.start()
            self.start_background()
            print(json.dumps({'ready': self.principal, 'boot': self.boot, 'proxy_port': self.endpoint['port']}), flush=True)
            self.log_health('start', started)
            while not self.stopped.wait(.2):
                if interval > 0 and time.monotonic() >= next_health:
                    next_health += interval
                    self.log_health('health', started)
                for link in self.links.values():
                    link.expire()
                if self.km:
                    self.km.store.expire()
                if self.proxy.process.poll() is not None:
                    raise RuntimeError('HAProxy exited')
                if worker and not worker.is_alive():
                    raise RuntimeError('heartbeat worker exited')
        finally:
            self.stopped.set()
            self.stop_background()
            self.server.close()
            if self.etsi:
                self.etsi.close()
            for link in self.links.values():
                link.close()
            self.proxy.close()
            if worker:
                worker.join(timeout=6)
            if self.km:
                self.km.control.running = False
                self.km.store.close()
