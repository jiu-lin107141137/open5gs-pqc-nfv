"""Synchronous direct-link KSA delivery and durable peer transactions.

No key material crosses inter-KM RPC. Each endpoint creates grants from its local
copy. Uncertain transactions never release reservations for reuse.
"""
import base64
import json
import threading
import time
import uuid
from distributed_qkdn.common.failures import KEY_FAILURE_CODES
from distributed_qkdn.config.km import delivery_window
from distributed_qkdn.common.key_size import blocks, split, validate_inputs
from .material import select, consume


class DeliveryError(ValueError):
    def __init__(self, status, message, code='delivery_rejected', reason=None):
        super().__init__(message)
        self.status, self.message = status, message
        self.code = code if isinstance(code, str) and code in KEY_FAILURE_CODES else 'delivery_rejected'
        # Fixed audit-only label (never sent to the SAE): missing, expired,
        # delivered, unauthorized, not_ready, ...
        self.reason = reason if reason in GRANT_FAILURE_REASONS else None


GRANT_FAILURE_REASONS = frozenset({'missing', 'expired', 'delivered', 'unauthorized', 'not_ready'})


def grant_failure_reason(row, master, slave):
    if not row:
        return 'missing'
    if (row['master'], row['slave']) != (master, slave):
        return 'unauthorized'
    if row['state'] == 'expired' or row['expires'] <= time.time():
        return 'expired'
    if row['state'] == 'delivered':
        return 'delivered'
    return 'not_ready'


class Delivery:
    def __init__(self, km, node, saes, links, client_factory):
        self.km, self.store, self.node = km, km.store, node
        self.saes = {s['id']: s for s in saes}
        self.links, self.client_factory = links, client_factory
        self.relay = None
        self.allocate_lock = threading.Lock()
        with self.store.lock, self.store.db:
            self.store.db.execute('CREATE TABLE IF NOT EXISTS deliveries (id TEXT PRIMARY KEY, plan TEXT NOT NULL, state TEXT NOT NULL)')
            self.store.db.execute("UPDATE deliveries SET state='uncertain' WHERE state IN ('preparing','prepared')")
        km.ksa.delivery = self

    def authorize(self, caller, other):
        a, b = self.saes.get(caller), self.saes.get(other)
        if not a or not b or a['node'] != self.node or other not in a['peers'] or caller not in b['peers']:
            raise DeliveryError(401, 'SAE pair is not authorized at this KME')
        if a['node'] == b['node']:
            raise DeliveryError(400, 'same-node delivery is unsupported')
        candidates = [l for l in self.links if {l['tx'], l['rx']} == {self.node, b['node']}]
        if not candidates and self.relay is None:
            raise DeliveryError(503, 'direct QKD link required; relay is not enabled')
        return b['node'], candidates

    def status(self, caller, other):
        target, links = self.authorize(caller, other)
        with self.store.lock, self.store.db:
            self.store._expire()
            counts = sum(self.store.db.execute("SELECT COALESCE(SUM(bits),0) FROM keys WHERE link=? AND state='available' AND expires>?",
                (l['id'],time.time()+delivery_window(self.store.policy)+1)).fetchone()[0]//256 for l in links)
        return {'source_KME_ID': self.node, 'target_KME_ID': target,
                'master_SAE_ID': caller, 'slave_SAE_ID': other, 'key_size': 256,
                'stored_key_count': counts, 'max_key_count': max(1, len(links))*(self.store.policy['capacity_bits']//256),
                'max_key_per_request': 16, 'max_key_size': 4096, 'min_key_size': 128, 'max_SAE_ID_count': 0}

    def validate_plan(self, caller, plan):
        fields = {'tx', 'source', 'target', 'master', 'slave', 'link', 'ids', 'outputs', 'expires'}
        if not isinstance(plan, dict) or set(plan) not in (fields,fields|{'size'},fields|{'input_bits'},fields|{'size','input_bits'}):
            raise ValueError('invalid delivery plan')
        if any(not isinstance(plan[k], str) or not 0 < len(plan[k]) <= 128 for k in ('tx', 'source', 'target', 'master', 'slave', 'link')):
            raise ValueError('invalid delivery identifiers')
        if caller != plan['source'] or self.node != plan['target']:
            raise PermissionError('wrong delivery peer')
        target, links = self.authorize(plan['slave'], plan['master'])
        if target != caller or plan['link'] not in {l['id'] for l in links}:
            raise PermissionError('wrong delivery route')
        if not isinstance(plan['ids'], list) or not isinstance(plan['outputs'], list) or not 1 <= len(plan['outputs']) <= 16:
            raise ValueError('invalid batch')
        blocks(plan.get('size',256))
        if 'input_bits' in plan:validate_inputs(plan['input_bits'],len(plan['ids']),len(plan['outputs'])*plan.get('size',256))
        elif len(plan['ids'])!=len(plan['outputs'])*blocks(plan.get('size',256)):raise ValueError('invalid batch')
        for items in (plan['ids'], plan['outputs']):
            if any(not isinstance(i, str) or not 0 < len(i) <= 128 for i in items) or len(set(items)) != len(items):
                raise ValueError('invalid key identifiers')
        if type(plan['expires']) not in (int, float) or not time.time() < plan['expires'] <= time.time()+self.store.policy['key_ttl_seconds']+5:
            raise ValueError('expired or invalid grant deadline')

    def journal(self, plan, stage):
        serialized = json.dumps(plan, sort_keys=True, allow_nan=False)
        old = self.store.db.execute('SELECT * FROM deliveries WHERE id=?', (plan['tx'],)).fetchone()
        if old:
            if old['plan'] != serialized:
                raise ValueError('conflicting delivery replay')
        else:
            if self.store.db.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0] >= 100000:
                raise ValueError('delivery journal full')
            self.store.db.execute('INSERT INTO deliveries VALUES (?,?,?)', (plan['tx'], serialized, stage))
        return old

    def reserve_batch(self, plan):
        # Caller holds the store transaction; do not nest Store.reserve transactions.
        for i,ident in enumerate(plan['ids']):
            row = self.store._row(ident)
            if row['link'] != plan['link'] or row['bits'] != plan.get('input_bits',[256]*len(plan['ids']))[i] or row['expires'] < plan['expires'] or row['state'] != 'available':
                raise ValueError('link key unavailable')
        for ident in plan['ids']:
            self.store.db.execute('UPDATE keys SET reservation=?,reserved_until=? WHERE id=?',
                (plan['tx'], time.time()+self.store.policy['reservation_ttl_seconds'], ident))
            self.store._transition(ident, 'reserved')

    def commit_batch(self, plan):
        if 'input_bits' in plan:
            size=plan.get('size',256)
            # Exact bytes are allocated contiguously across outputs and inputs.
            data=consume(self.store,plan['ids'],len(plan['outputs'])*size,plan['tx'])
            for i,output in enumerate(plan['outputs']):
                self.store.db.execute('INSERT INTO grants VALUES (?,?,?,?,?,?,?,?)',
                    (output,plan['master'],plan['slave'],data[i*(size//8):(i+1)*(size//8)],
                     plan['expires'],'ready',plan['ids'][0],plan['tx']))
            self.store.db.execute("UPDATE deliveries SET state='committed' WHERE id=?",(plan['tx'],))
            return
        material=[]
        for ident in plan['ids']:
            row = self.store._row(ident)
            if row['state'] != 'reserved' or row['reservation'] != plan['tx'] or row['expires'] <= time.time():
                raise ValueError('reservation unavailable')
            material.append(row['material'])
        keys=split(b''.join(material),len(plan['outputs']),plan.get('size',256))
        stride=blocks(plan.get('size',256))
        for i,output in enumerate(plan['outputs']):
            self.store.db.execute('INSERT INTO grants VALUES (?,?,?,?,?,?,?,?)',
                (output, plan['master'], plan['slave'], keys[i], plan['expires'], 'ready', plan['ids'][i*stride], plan['tx']))
        for ident in plan['ids']:
            self.store._transition(ident, 'consumed')
        self.store.db.execute("UPDATE deliveries SET state='committed' WHERE id=?", (plan['tx'],))

    def peer(self, caller, operation, payload):
        if not isinstance(payload, dict) or set(payload) != {'plan'}:
            raise ValueError('invalid delivery request')
        plan = payload['plan']
        self.validate_plan(caller, plan)
        with self.store.lock, self.store.db:
            self.store._expire()
            old = self.journal(plan, 'preparing')
            if operation == 'prepare':
                if old:
                    if old['state'] not in ('prepared', 'committed'):
                        raise ValueError('uncertain transaction')
                    return {'prepared': True}
                self.reserve_batch(plan)
                self.store.db.execute("UPDATE deliveries SET state='prepared' WHERE id=?", (plan['tx'],))
                return {'prepared': True}
            if operation == 'commit':
                if not old or old['state'] not in ('prepared', 'committed'):
                    raise ValueError('transaction not prepared')
                if old['state'] == 'prepared':
                    self.commit_batch(plan)
                return {'committed': True}
            raise ValueError('invalid delivery operation')

    def uncertain(self, plan):
        with self.store.lock, self.store.db:
            self.store.db.execute("UPDATE deliveries SET state='uncertain' WHERE id=? AND state!='committed'", (plan['tx'],))
            for ident in plan['ids']:
                row = self.store._row(ident)
                if row['state'] == 'reserved' and row['reservation'] == plan['tx']:
                    self.store._transition(ident, 'uncertain')

    def get_keys(self, caller, other, number=1, size=256):
        target, links = self.authorize(caller, other)
        try:per_key=blocks(size)
        except ValueError:raise DeliveryError(400,'size must be a multiple of 8 between 128 and 4096 bits') from None
        if type(number) is not int or not 1 <= number <= 16:
            raise DeliveryError(400, 'request supports 1 to 16 keys')
        if not links:
            return self.relay.allocate(caller, other, number, size)
        with self.allocate_lock:
            with self.store.lock, self.store.db:
                self.store._expire()
                selected = None
                for link in links:
                    rows = self.store.db.execute("SELECT id,expires,bits FROM keys WHERE link=? AND bits BETWEEN 8 AND 4096 "
                        "AND state='available' AND expires>? ORDER BY created,id LIMIT ?",
                        (link['id'], time.time()+delivery_window(self.store.policy)+1, 512)).fetchall()
                    rows=select(rows,number*size)
                    if rows:
                        selected = (link, rows)
                        break
                if selected is None:
                    raise DeliveryError(503, 'insufficient local keys', 'insufficient_local_keys')
                link, rows = selected
                # Leave a clock-skew margin; destination enforces its own earlier expiry.
                plan = {'tx': str(uuid.uuid4()), 'source': self.node, 'target': target,
                        'master': caller, 'slave': other, 'link': link['id'],
                        'ids': [r['id'] for r in rows], 'outputs': [str(uuid.uuid4()) for _ in rows],
                        'expires': min(r['expires'] for r in rows)-1}
                plan['outputs']=[str(uuid.uuid4()) for _ in range(number)]
                plan['input_bits']=[r['bits'] for r in rows]
                if size!=256:plan['size']=size
                self.journal(plan, 'preparing')
                self.reserve_batch(plan)
            client = self.client_factory(target)
            try:
                client.request(target, 'delivery', 'prepare', {'plan': plan})
                client.request(target, 'delivery', 'commit', {'plan': plan})
                with self.store.lock, self.store.db:
                    self.store._expire()
                    self.commit_batch(plan)
                return self.retrieve_batch(caller, other, plan['outputs'], master_side=True)
            except (OSError, RuntimeError, ValueError):
                self.uncertain(plan)
                raise DeliveryError(503, 'delivery outcome uncertain; keys will not be reused', 'delivery_outcome_uncertain') from None
            finally:
                client.shutdown()

    def retrieve_batch(self, caller, other, ids, master_side=False):
        self.authorize(caller, other)
        if not isinstance(ids, list) or not 1 <= len(ids) <= 16 or any(not isinstance(i, str) or not 0 < len(i) <= 128 for i in ids) or len(set(ids)) != len(ids):
            raise DeliveryError(400, 'invalid key IDs')
        master, slave = (caller, other) if master_side else (other, caller)
        with self.store.lock, self.store.db:
            self.store._expire()
            rows = [self.store.db.execute('SELECT * FROM grants WHERE id=?', (ident,)).fetchone() for ident in ids]
            if any(row and (row['master'], row['slave']) != (master, slave) for row in rows):
                raise DeliveryError(401, 'key unavailable or not authorized for this SAE pair', 'key_unavailable_or_unauthorized',
                                    'unauthorized')
            if any(not row or row['state'] != 'ready' for row in rows):
                reason = next(grant_failure_reason(row, master, slave) for row in rows if not row or row['state'] != 'ready')
                raise DeliveryError(400, 'one or more keys specified are not found on KME', 'key_unavailable_or_unauthorized',
                                    reason)
            # key_ID_extension.expires: the grant's UNIX expiry, so an SAE that holds
            # keys before use can discard them in time (ETSI 014 extension object).
            keys = [{'key_ID': row['id'], 'key_ID_extension': {'expires': row['expires']},
                     'key': base64.b64encode(row['material']).decode()} for row in rows]
            self.store.db.executemany("UPDATE grants SET state='delivered',material=NULL WHERE id=?", [(ident,) for ident in ids])
            return {'keys': keys}
