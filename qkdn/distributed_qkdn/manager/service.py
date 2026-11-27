"""Network controller runtime. No local QKD modules or node key stores."""
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from distributed_qkdn.common.service import BaseService
from .links import ControllerControl
from .generation import GenerationWorker
from .relay import RelayController
from .recovery import RecoveryWorker
from .telemetry import Telemetry, relay_summary
from .dashboard.server import Dashboard
from distributed_qkdn.config.generation import settings


class ManagerService(BaseService):
    def __init__(self, config, directory):
        super().__init__(config, config['controller'], directory)
        self.telemetry = Telemetry(config)
        dashboard_config = self.telemetry.settings
        self.dashboard = Dashboard(self.dashboard_snapshot, dashboard_config['port']) if dashboard_config['enabled'] else None
        self.reports = {}
        self.report_lock = threading.Lock()
        self.controller_controls = {link['id']: ControllerControl(
            Path(directory) / self.principal / 'links' / (link['id'].encode().hex()+'.json'), link, self.make_client)
            for link in config['links']}
        self.controller_round_locks = {link['id']: threading.Lock() for link in config['links']}
        self.command_guards = {link['id']: threading.Lock() for link in config['links']}
        self.command_pending = {link['id']: threading.Event() for link in config['links']}
        self.relay = RelayController(config, directory, self.make_client, self.controller_controls)
        self.recovery = RecoveryWorker(self)
        self.generation_settings = settings(config.get('generation', {}), config.get('km', {}))
        self.generation_workers = {ident: GenerationWorker(ident, self, self.generation_settings)
                                   for ident in self.controller_controls} if self.generation_settings['enabled'] else {}

    def status_details(self):
        return {'recovery': self.recovery.status(), 'telemetry': self.telemetry.snapshot(history=False),
                'dashboard_url': f'http://127.0.0.1:{self.dashboard.port}' if self.dashboard else None,
                'relay': self.relay.status(), 'generation': {'settings': self.generation_settings,
                               'links': {ident: worker.status() for ident, worker in self.generation_workers.items()}},
                'link_control': {}, 'desired_links': {name: control.record for name, control in self.controller_controls.items()},
                'sae_requests': {}, 'km': None, 'links': {}, 'roles': ['controller'],
                'reports': self.report_snapshot()}

    def dispatch(self, caller, request):
        if request['rp'] != 'deployment':
            raise PermissionError('controller accepts only deployment RPC')
        op, payload = request['op'], request['payload']
        if op == 'relay_request' and caller in self.nodes:
            return self.relay.request(caller, payload)
        if op == 'status' and caller == self.controller:
            return self.status()
        if op == 'control_link' and caller == self.controller and self.principal == self.controller:
            if not isinstance(payload, dict) or set(payload) - {'link', 'action', 'patch'} or not {'link', 'action'} <= set(payload):
                raise ValueError('invalid link control request')
            ident = payload['link']
            if ident not in self.controller_controls:
                raise ValueError('unknown link')
            with self.command_boundary(ident):
                control = self.controller_controls[ident]
                if payload['action'] == 'reconcile':
                    return control.reconcile()
                patch = payload.get('patch', {})
                if not isinstance(patch, dict):
                    raise ValueError('invalid parameter patch')
                return control.update(payload['action'], patch)
        if op == 'run_link' and caller == self.controller and self.principal == self.controller:
            if not isinstance(payload, dict) or set(payload) != {'link'}:
                raise ValueError('invalid run command')
            link = next((l for l in self.config['links'] if l['id'] == payload['link']), None)
            if link is None:
                raise ValueError('unknown link')
            ident = link['id']
            with self.command_boundary(ident):
                return self.run_round_locked(ident)
        if op == 'probe' and caller in self.nodes:
            return {'id': self.principal, 'boot': self.boot, 'ready': True}
        if op == 'heartbeat' and self.principal == self.controller and caller in self.nodes:
            response = self.telemetry.receive(caller, payload)
            with self.report_lock:
                self.reports[caller] = {'boot': payload['boot'], 'seq': payload['seq'], 'received_monotonic': time.monotonic()}
            return response
        raise PermissionError('operation not authorized')

    @contextmanager
    def command_boundary(self, ident):
        if not self.command_guards[ident].acquire(blocking=False):
            raise ValueError('another command is pending on this link')
        acquired = False
        self.command_pending[ident].set()
        try:
            acquired = self.controller_round_locks[ident].acquire(timeout=6)
            if not acquired:
                raise ValueError('link busy; command did not execute')
            yield
        finally:
            if acquired:
                self.controller_round_locks[ident].release()
            self.command_pending[ident].clear()
            self.command_guards[ident].release()

    def run_round_locked(self, ident):
        control = self.controller_controls[ident]
        link = control.link
        agreement = control.agreement()
        session = uuid.uuid4().hex
        for node, operation in [(link['rx'], 'arm'), (link['tx'], 'run')]:
            client = self.make_client(node)
            try:
                result = client.request(node, 'bb84', operation, {'link': ident, 'session': session, **agreement})
            finally:
                client.shutdown()
        return result

    def start_background(self):
        self.recovery.thread.start()
        if self.dashboard:
            self.dashboard.start()
            print(f"Dashboard: http://127.0.0.1:{self.dashboard.port}", flush=True)
        for worker in self.generation_workers.values():
            worker.thread.start()

    def stop_background(self):
        if self.recovery.thread.ident is not None:
            self.recovery.thread.join(timeout=16)
        if self.dashboard:
            self.dashboard.close()
        for worker in self.generation_workers.values():
            if worker.thread.ident is not None:
                worker.thread.join(timeout=16)

    def dashboard_snapshot(self):
        return {'server_time': time.time(), 'manager': {'id': self.principal, 'boot': self.boot,
            'proxy_alive': self.proxy.process is not None and self.proxy.process.poll() is None,
            'generation': {'settings': self.generation_settings, 'links': {ident: worker.status() for ident, worker in self.generation_workers.items()}},
            'relay': relay_summary(self.relay.status()),
            'recovery': self.recovery.status(),
            'desired_links': {ident: {'version': c.record['version'], 'mode': c.record['mode'],
                'blocked': c.record['blocked'], 'pending': c.record['pending'] is not None,
                'parameters': c.record['parameters']} for ident, c in self.controller_controls.items()}},
            'topology': {'nodes': [n['id'] for n in self.config['nodes']],
                         'links': [{k: link[k] for k in ('id', 'tx', 'rx')} for link in self.config['links']]},
            'capacity_bits': self.config.get('km', {}).get('capacity_bits', 160000000),
            'nodes': self.telemetry.snapshot()}

    def report_snapshot(self):
        with self.report_lock:
            return {name: dict(report) for name, report in self.reports.items()}

