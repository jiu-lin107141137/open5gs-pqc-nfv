"""Node-side link update validation and round gating."""
import json
from pathlib import Path
import uuid
from distributed_qkdn.common.agreement import initial, save, digest
from distributed_qkdn.config.quantum import parameters

class EndpointControl:
    def __init__(self, path, session):
        self.path, self.session = Path(path), session
        self.record = json.loads(self.path.read_text()) if self.path.exists() else initial(session.link)
        session.p = parameters(self.record['parameters'])
        session.version = self.record['version']
        save(self.path, self.record)

    def status(self):
        with self.session.lock:
            return json.loads(json.dumps(self.record))

    def ensure_round(self, version, fingerprint):
        r = self.record
        if r['blocked'] or r['mode'] != 'running' or version != r['version'] or fingerprint != digest(r['parameters']):
            raise ValueError('link paused, stopped, or configuration agreement missing')

    def command(self, operation, proposal):
        with self.session.lock:
            if operation == 'status':
                return self.status()
            if not isinstance(proposal, dict) or set(proposal) != {'version', 'parameters', 'mode', 'transaction'}:
                raise ValueError('invalid link proposal')
            if type(proposal['version']) is not int or not isinstance(proposal['transaction'], str) or len(proposal['transaction']) != 32:
                raise ValueError('invalid proposal identity')
            if proposal['mode'] not in ('running', 'paused', 'stopped') or parameters(proposal['parameters']) != proposal['parameters']:
                raise ValueError('invalid proposal parameters')
            r = self.record
            if operation == 'prepare':
                s = self.session.state
                if s and s['stage'] not in ('complete', 'aborted'):
                    raise ValueError('round active; update requires round boundary')
                same = proposal['version'] == r['version'] and all(proposal[k] == r[k] for k in proposal)
                if r['pending'] is not None and r['pending'] != proposal:
                    raise ValueError('different update pending')
                if not same and proposal['version'] != r['version'] + 1:
                    raise ValueError('configuration version conflict')
                r = {**r, 'pending': proposal, 'blocked': True}
            elif operation == 'activate':
                if r['pending'] != proposal or not r['blocked']:
                    raise ValueError('proposal not prepared')
                r = {**r, **proposal}
            elif operation == 'release':
                if r['pending'] != proposal or any(proposal[k] != r[k] for k in proposal):
                    raise ValueError('proposal not activated')
                r = {**r, 'pending': None, 'blocked': False}
            else:
                raise ValueError('invalid control operation')
            save(self.path, r)
            self.record = r
            self.session.p = dict(r['parameters'])
            self.session.version = r['version']
            return self.status()


