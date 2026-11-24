"""Trusted-hop KMA relay. End keys exist only at endpoint KSAs and trusted hops."""
import base64
import hashlib
import json
import threading
import time

from distributed_qkdn.common.relay import validate, xor
from .delivery import DeliveryError
from distributed_qkdn.common.failures import KEY_FAILURE_CODES
from distributed_qkdn.config.km import delivery_window
from distributed_qkdn.common.key_size import blocks, split
from .material import consume


class Relay:
    def __init__(self, delivery, controller, controller_client):
        self.delivery, self.store, self.node = delivery, delivery.store, delivery.node
        self.controller, self.controller_client = controller, controller_client
        self.allocate_lock = threading.Lock()
        with self.store.lock, self.store.db:
            self.store.db.execute('CREATE TABLE IF NOT EXISTS relays (id TEXT PRIMARY KEY, plan TEXT NOT NULL, state TEXT NOT NULL, digest TEXT)')
            self.store.db.execute("UPDATE relays SET state='uncertain' WHERE state IN ('prepared','forwarding')")
        delivery.relay = self

    def status(self):
        with self.store.lock:
            counts = {row['state']: row['n'] for row in self.store.db.execute('SELECT state,COUNT(*) AS n FROM relays GROUP BY state')}
            row = self.store.db.execute('SELECT plan,state FROM relays ORDER BY rowid DESC LIMIT 1').fetchone()
            return {'counts': counts, 'last': {'plan': json.loads(row['plan']), 'state': row['state']} if row else None}

    def inventory(self, link):
        if link not in self.store.links:
            raise ValueError('unknown link')
        with self.store.lock, self.store.db:
            self.store._expire()
            return [{'id': r['id'], 'expires': r['expires'],'bits':r['bits']} for r in self.store.db.execute(
                "SELECT id,expires,bits FROM keys WHERE link=? AND bits BETWEEN 8 AND 4096 AND state='available' "
                "AND expires>? ORDER BY created,id LIMIT 512",
                (link, time.time()+delivery_window(self.store.policy)+1))]

    def call(self, node, op, payload):
        client = self.delivery.client_factory(node)
        try:
            return client.request(node, 'relay', op, payload)
        finally:
            client.shutdown()

    def prepare(self, plan):
        validate(plan, list(self.delivery.saes.values()), self.delivery.links)
        if self.node not in plan['nodes']:
            raise PermissionError('node outside route')
        serialized = json.dumps(plan, sort_keys=True)
        with self.store.lock, self.store.db:
            self.store._expire()
            old = self.store.db.execute('SELECT * FROM relays WHERE id=?', (plan['tx'],)).fetchone()
            if old:
                if old['plan'] != serialized or old['state'] not in ('prepared', 'done'):
                    raise ValueError('conflicting or uncertain relay')
                return {'prepared': True}
            if self.store.db.execute('SELECT COUNT(*) FROM relays').fetchone()[0] >= 100000:
                raise ValueError('relay journal full')
            if any(self.store.db.execute('SELECT 1 FROM grants WHERE id=?', (ident,)).fetchone() for ident in plan['outputs']):
                raise ValueError('relay output ID already allocated')
            pos = plan['nodes'].index(self.node)
            for edge in (pos-1, pos):
                if not 0 <= edge < len(plan['links']):
                    continue
                peer = plan['nodes'][edge if edge < pos else edge+1]
                for i,ident in enumerate(plan['ids'][edge]):
                    row = self.store._row(ident)
                    expected=plan['input_bits'][edge][i] if 'input_bits' in plan else 256
                    if row['link'] != plan['links'][edge] or row['peer'] != peer or row['bits'] != expected or row['state'] != 'available' or row['expires'] < plan['expires']:
                        raise ValueError('relay resources unavailable')
                for ident in plan['ids'][edge]:
                    self.store.db.execute('UPDATE keys SET reservation=?,reserved_until=? WHERE id=?',
                        (plan['tx'], time.time()+self.store.policy['reservation_ttl_seconds'], ident))
                    self.store._transition(ident, 'reserved')
            self.store.db.execute('INSERT INTO relays VALUES (?,?,?,NULL)', (plan['tx'], serialized, 'prepared'))
            return {'prepared': True}

    def consume_edge(self, plan, edge):
        # Runs inside the same transaction as the forwarding-state transition.
        if 'input_bits' in plan:
            size=plan.get('size',256)*len(plan['outputs'])*(2 if edge==0 else 1)
            return consume(self.store,plan['ids'][edge],size,plan['tx'])
        keys = []
        for ident in plan['ids'][edge]:
            row = self.store._row(ident)
            if row['state'] != 'reserved' or row['reservation'] != plan['tx']:
                raise ValueError('relay reservation unavailable')
            keys.append(row['material'])
            self.store._transition(ident, 'consumed')
        return keys

    def grant(self, plan, secret):
        size=plan.get('size',256)
        material=([secret[i*(size//8):(i+1)*(size//8)] for i in range(len(plan['outputs']))]
                  if 'input_bits' in plan else split(secret,len(plan['outputs']),size))
        for i, ident in enumerate(plan['outputs']):
            self.store.db.execute('INSERT INTO grants VALUES (?,?,?,?,?,?,?,?)',
                (ident, plan['master'], plan['slave'], material[i], plan['expires'], 'ready', 'relay:'+plan['tx'], plan['tx']))

    def forward(self, caller, ident, ciphertext=None):
        digest = hashlib.sha256(ciphertext).hexdigest() if ciphertext is not None else 'source'
        with self.store.lock, self.store.db:
            self.store._expire()
            row = self.store.db.execute('SELECT * FROM relays WHERE id=?', (ident,)).fetchone()
            if not row:
                raise ValueError('unknown relay')
            plan = json.loads(row['plan'])
            validate(plan, list(self.delivery.saes.values()), self.delivery.links)
            pos = plan['nodes'].index(self.node)
            if (pos == 0 and (caller != self.controller or ciphertext is not None)) or (pos > 0 and (caller != plan['nodes'][pos-1] or ciphertext is None)):
                raise PermissionError('wrong relay predecessor')
            packed='input_bits' in plan
            count=len(plan['outputs'])*blocks(plan.get('size',256))
            length=len(plan['outputs'])*plan.get('size',256)//8 if packed else count*32
            if ciphertext is not None and len(ciphertext) != length:
                raise ValueError('invalid relay ciphertext')
            if row['state'] == 'done' and row['digest'] == digest:
                return {'outputs': plan['outputs']}
            if row['state'] != 'prepared':
                raise ValueError('relay outcome uncertain')
            if pos == 0:
                first = self.consume_edge(plan, 0)
                secret = first[:length] if packed else b''.join(first[:count])
                outgoing = xor(secret, first[length:] if packed else b''.join(first[count:]))
            else:
                incoming = self.consume_edge(plan, pos-1)
                pads = incoming[length:] if packed and pos==1 else incoming[count:] if pos==1 else incoming
                secret = xor(ciphertext,pads if packed else b''.join(pads))
                edge=self.consume_edge(plan,pos) if pos<len(plan['links']) else None
                outgoing = xor(secret,edge if packed else b''.join(edge)) if edge is not None else None
            self.store.db.execute("UPDATE relays SET state='forwarding',digest=? WHERE id=?", (digest, ident))
            if pos == len(plan['nodes'])-1:
                self.grant(plan, secret)
                self.store.db.execute("UPDATE relays SET state='done' WHERE id=?", (ident,))
                return {'outputs': plan['outputs']}
        # Never hold a local database lock across a remote hop.
        try:
            self.call(plan['nodes'][pos+1], 'forward', {'tx': ident, 'ciphertext': base64.b64encode(outgoing).decode()})
            with self.store.lock, self.store.db:
                self.store._expire()
                if plan['expires'] <= time.time():
                    raise ValueError('relay expired during forwarding')
                if pos == 0:
                    self.grant(plan, secret)
                self.store.db.execute("UPDATE relays SET state='done' WHERE id=?", (ident,))
            return {'outputs': plan['outputs']}
        except (OSError, RuntimeError, ValueError):
            self.quarantine(ident)
            raise

    def quarantine(self, ident):
        with self.store.lock, self.store.db:
            row = self.store.db.execute('SELECT * FROM relays WHERE id=?', (ident,)).fetchone()
            if not row or row['state'] == 'done':
                return
            plan = json.loads(row['plan'])
            self.store.db.execute("UPDATE relays SET state='uncertain' WHERE id=?", (ident,))
            for batch in plan['ids']:
                for key_id in batch:
                    key = self.store.db.execute('SELECT state,reservation FROM keys WHERE id=?', (key_id,)).fetchone()
                    if key and key['state'] == 'reserved' and key['reservation'] == ident:
                        self.store._transition(key_id, 'uncertain')

    def peer(self, caller, operation, payload):
        if not isinstance(payload, dict):
            raise ValueError('invalid relay payload')
        if operation in ('prepare', 'inventory', 'execute', 'quarantine') and caller != self.controller:
            raise PermissionError('controller authority required')
        if operation == 'inventory' and set(payload) == {'link'}:
            return self.inventory(payload['link'])
        if operation == 'prepare' and set(payload) == {'plan'}:
            return self.prepare(payload['plan'])
        if operation in ('execute', 'quarantine') and set(payload) == {'tx'} and isinstance(payload['tx'], str):
            if operation == 'execute':
                return self.forward(caller, payload['tx'])
            self.quarantine(payload['tx'])
            return {'quarantined': True}
        if operation == 'forward' and set(payload) == {'tx', 'ciphertext'} and isinstance(payload['tx'], str) and isinstance(payload['ciphertext'], str):
            return self.forward(caller, payload['tx'], base64.b64decode(payload['ciphertext'], validate=True))
        raise ValueError('invalid relay operation')

    def allocate(self, caller, other, number, size=256):
        with self.allocate_lock:
            client = self.controller_client()
            try:
                demand={'master':caller,'slave':other,'number':number}
                if size!=256:demand['size']=size
                response = client.request(self.controller, 'deployment', 'relay_request',demand)
                if 'error' in response:
                    code = response['error']
                    code = code if isinstance(code, str) and code in KEY_FAILURE_CODES else 'relay_unavailable_or_uncertain'
                    raise DeliveryError(503, 'relay request failed; no automatic retry', code)
                return self.delivery.retrieve_batch(caller, other, response['outputs'], master_side=True)
            except DeliveryError:
                raise
            except (OSError, RuntimeError, ValueError):
                raise DeliveryError(503, 'relay unavailable or uncertain; no automatic retry', 'relay_unavailable_or_uncertain') from None
            finally:
                client.shutdown()
