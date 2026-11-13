"""Shared process lifecycle and authenticated RPC infrastructure."""
import json
import signal
import threading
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

    def run(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self.stopped.set())
        worker = None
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
            while not self.stopped.wait(.2):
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
