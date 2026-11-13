"""Controller-side link orchestration and durable agreements."""
import json
from pathlib import Path
import uuid
from distributed_qkdn.common.agreement import initial, save, digest
from distributed_qkdn.config.quantum import parameters

class ControllerControl:
    def __init__(self, path, link, client_factory):
        self.path, self.link, self.client_factory = Path(path), link, client_factory
        self.record = json.loads(self.path.read_text()) if self.path.exists() else initial(link)
        save(self.path, self.record)

    def remote(self, node, operation, proposal=None):
        client = self.client_factory(node)
        try:
            return client.request(node, 'link-control', operation,
                                  {'link': self.link['id'], 'proposal': proposal})
        finally:
            client.shutdown()

    def agreement(self):
        if self.record['pending'] or self.record['blocked'] or self.record['mode'] != 'running':
            raise ValueError('link not ready; reconcile or resume link first')
        for node in (self.link['rx'], self.link['tx']):
            actual = self.remote(node, 'status')
            if actual != self.record:
                raise ValueError('endpoint configuration mismatch; reconcile link')
        return {'configuration_version': self.record['version'],
                'configuration_digest': digest(self.record['parameters'])}

    def update(self, action, patch=None):
        if self.record['pending']:
            raise ValueError('update pending; reconcile link first')
        modes = {'establish': 'running', 'resume': 'running', 'pause': 'paused', 'stop': 'stopped',
                 'configure': self.record['mode']}
        if action not in modes or (patch and action != 'configure'):
            raise ValueError('invalid control action')
        if action == 'resume' and self.record['mode'] == 'stopped':
            raise ValueError('stopped link must be established')
        p = parameters({**self.record['parameters'], **(patch or {})})
        proposal = {'version': self.record['version'] + 1, 'parameters': p,
                    'mode': modes[action], 'transaction': uuid.uuid4().hex}
        self.record = {**self.record, 'pending': proposal, 'blocked': True}
        save(self.path, self.record)
        return self.reconcile()

    def reconcile(self):
        proposal = self.record['pending']
        if proposal is None:
            # Reassert the last agreement after a node loses its control file.
            if self.record['transaction'] is None:
                return self.update('configure', {})
            proposal = {k: self.record[k] for k in ('version', 'parameters', 'mode', 'transaction')}
            self.record = {**self.record, 'pending': proposal, 'blocked': True}
            save(self.path, self.record)
        for operation in ('prepare', 'activate', 'release'):
            for node in (self.link['rx'], self.link['tx']):
                self.remote(node, operation, proposal)
        self.record = {**proposal, 'pending': None, 'blocked': False}
        save(self.path, self.record)
        return self.record
