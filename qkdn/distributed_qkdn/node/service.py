"""Node runtime: QKD modules, KM, ETSI interfaces, and controller commands."""
from pathlib import Path
from distributed_qkdn.config.dashboard import settings as dashboard_settings
from distributed_qkdn.common.service import BaseService
from distributed_qkdn.common.transport import Client
from distributed_qkdn.common.security.identity import identity
from .quantum.bb84 import LinkSession
from .control.links import EndpointControl
from .km import KeyManager
from .km.delivery import Delivery
from .km.relay import Relay
from .km.recovery import Recovery
from .interfaces.etsi014 import ETSIServer


class NodeService(BaseService):
    def __init__(self, config, endpoint, directory):
        super().__init__(config, endpoint, directory)
        link_peers = {link['id']: link['rx'] if link['tx'] == self.principal else link['tx']
                      for link in config['links'] if self.principal in (link['tx'], link['rx'])}
        self.telemetry_sequence = 0
        self.controller_tls = {}
        self.telemetry_interval = dashboard_settings(config.get('dashboard', {}))['telemetry_interval_seconds']
        self.km = KeyManager(Path(directory) / self.principal / 'km.sqlite3', self.principal,
                             link_peers, config.get('km', {}))
        self.delivery = Delivery(self.km, self.principal, config.get('saes', []), config['links'], self.make_client)
        self.relay = Relay(self.delivery, self.controller, lambda: Client(
            self.principal, self.tls_client, config['controller'], timeout=20))
        self.recovery = Recovery(self.km.store, self.relay)
        self.etsi = ETSIServer(identity(config, self.principal, True,
            [sae['id'] for sae in config.get('saes', []) if sae['node'] == self.principal]),
            self.km.ksa) if 'etsi_port' in endpoint else None
        self.links = {link['id']: LinkSession(self.principal, link, self.make_client, self.stopped, self.km.kma)
                      for link in config['links'] if self.principal in (link['tx'], link['rx'])}
        self.link_controls = {name: EndpointControl(Path(directory) / self.principal / 'links' / (name.encode().hex()+'.json'), session)
                              for name, session in self.links.items()}

    def status_details(self):
        return {'transport': self.controller_tls, 'relay': self.relay.status(), 'link_control': {name: control.status() for name, control in self.link_controls.items()},
                'desired_links': {}, 'sae_requests': self.etsi.metrics() if self.etsi else {},
                'km': self.km.status(), 'links': {name: link.snapshot() for name, link in self.links.items()},
                'roles': ['KMA', 'KSA', 'KM control'], 'reports': {}}

    def dispatch(self, caller, request):
        if request['rp'] == 'recovery':
            if caller != self.controller:
                raise PermissionError('controller authority required')
            return self.recovery.peer(request['op'], request['payload'])
        if request['rp'] == 'relay':
            if caller != self.controller and caller not in self.nodes:
                raise PermissionError('node or controller identity required')
            return self.relay.peer(caller, request['op'], request['payload'])
        if request['rp'] == 'delivery':
            if not self.delivery or caller not in self.nodes:
                raise PermissionError('node identity required')
            return self.delivery.peer(caller, request['op'], request['payload'])
        if request['rp'] == 'link-control':
            if caller != self.controller:
                raise PermissionError('controller identity required')
            payload = request['payload']
            if not isinstance(payload, dict) or set(payload) != {'link', 'proposal'} or payload['link'] not in self.link_controls:
                raise ValueError('invalid control target')
            return self.link_controls[payload['link']].command(request['op'], payload['proposal'])
        if request['rp'] == 'kma':
            payload = request['payload']
            if not self.km or not isinstance(payload, dict) or payload.get('link') not in self.links:
                raise ValueError('invalid KMA request')
            link = self.links[payload['link']].link
            if caller != link['tx'] or self.principal != link['rx']:
                raise PermissionError('wrong KMA peer or role')
            if request['op'] == 'prepare' and set(payload) == {'link', 'key_id', 'proof'}:
                return self.km.store.prepare(link['id'], payload['key_id'], caller, payload['proof'])
            if request['op'] == 'activate' and set(payload) == {'link', 'key_id'}:
                return self.km.store.activate(link['id'], payload['key_id'], caller)
            raise ValueError('invalid KMA operation')
        if request['rp'] == 'bb84':
            payload = request['payload']
            if not isinstance(payload, dict) or payload.get('link') not in self.links:
                raise ValueError('invalid link')
            link = self.links[payload['link']]
            session = payload.get('session')
            if not isinstance(session, str) or len(session) != 32:
                raise ValueError('invalid session')
            operation = request['op']
            if caller == self.controller and operation in ('arm', 'run'):
                if operation == 'arm' and self.principal == link.link['rx']:
                    with link.lock:
                        self.link_controls[payload['link']].ensure_round(payload.get('configuration_version'), payload.get('configuration_digest'))
                        link.arm(session)
                    return {'armed': True}
                if operation == 'run' and self.principal == link.link['tx']:
                    with link.lock:
                        self.link_controls[payload['link']].ensure_round(payload.get('configuration_version'), payload.get('configuration_digest'))
                        return link.run_tx(session)
                raise PermissionError('wrong endpoint role')
            if caller != link.link['tx'] or self.principal != link.link['rx']:
                raise PermissionError('wrong link peer')
            if payload.get('configuration_version') != link.version:
                raise ValueError('missing or mismatched round configuration')
            return link.handle(operation, payload)
        if request['dst'] != self.principal or request['rp'] != 'deployment':
            raise PermissionError('invalid destination')
        op, payload = request['op'], request['payload']
        if op == 'pool_status' and caller == self.controller:
            if not isinstance(payload, dict) or set(payload) not in ({'link'}, {'link', 'horizon_seconds'}):
                raise ValueError('invalid pool request')
            return self.km.store.pool_status(payload['link'], payload.get('horizon_seconds'))
        if op == 'status' and caller == self.controller:
            return self.status()
        if op == 'ping' and caller in self.nodes and self.principal in self.nodes:
            adjacent = any({link['tx'], link['rx']} == {caller, self.principal} for link in self.config['links'])
            if adjacent:
                return {'id': self.principal, 'boot': self.boot}
        raise PermissionError('operation not authorized')

    def heartbeat(self):
        while not self.stopped.is_set():
            client = Client(self.principal, self.tls_client, self.config['controller'])
            try:
                self.telemetry_sequence += 1
                snapshot = self.status()
                client.request(self.controller, 'deployment', 'heartbeat',
                    {'boot': self.boot, 'seq': self.telemetry_sequence, 'snapshot': snapshot})
                self.controller_tls = dict(client.last_handshake)
            except (OSError, RuntimeError, ValueError):
                pass
            finally:
                client.shutdown()
            self.stopped.wait(self.telemetry_interval)

