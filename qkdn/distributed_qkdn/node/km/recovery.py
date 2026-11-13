"""Controller-only, bounded metadata inspection and monotonic retirement."""
import json
import time


LIMIT = 128
GRACE_SECONDS = 60


class Recovery:
    def __init__(self, store, relay):
        self.store, self.relay = store, relay
        with store.lock, store.db:
            store.db.execute('CREATE TABLE IF NOT EXISTS delivery_recovery '
                             '(id TEXT PRIMARY KEY, first_seen REAL NOT NULL)')
            store.db.execute('CREATE INDEX IF NOT EXISTS recovery_events_state_seq ON events(state,seq)')

    def peer(self, operation, payload):
        if not isinstance(payload, dict):
            raise ValueError('invalid recovery payload')
        store = self.store
        if operation == 'direct_page' and set(payload) == {'after'}:
            after = payload['after']
            if type(after) is not int or after < 0:
                raise ValueError('invalid delivery cursor')
            with store.lock, store.db:
                store.db.execute("INSERT OR IGNORE INTO delivery_recovery SELECT id,? FROM deliveries WHERE state='uncertain'",
                                 (time.time(),))
                rows = store.db.execute("SELECT d.rowid,d.plan FROM deliveries d JOIN delivery_recovery r ON r.id=d.id "
                    "WHERE d.state='uncertain' AND d.rowid>? AND r.first_seen<=? ORDER BY d.rowid LIMIT 16",
                    (after, time.time()-GRACE_SECONDS)).fetchall()
                return {'rows': [{'cursor': r['rowid'], 'plan': json.loads(r['plan'])} for r in rows
                                 if json.loads(r['plan'])['source'] == store.node],
                        'next': rows[-1]['rowid'] if len(rows) == 16 else 0}
        if operation in ('direct_state', 'retire_direct') and set(payload) == {'plan'}:
            plan = payload['plan']
            if not isinstance(plan, dict) or not isinstance(plan.get('tx'), str):
                raise ValueError('invalid direct plan')
            with store.lock, store.db:
                row = store.db.execute('SELECT plan,state FROM deliveries WHERE id=?', (plan['tx'],)).fetchone()
                if not row:
                    return {'state': 'missing', 'retired': 0}
                if json.loads(row['plan']) != plan:
                    raise ValueError('conflicting direct recovery plan')
                if operation == 'direct_state':
                    return {'state': row['state']}
                # The controller authorizes retirement only after confirming the
                # source journal is terminally uncertain. No key is resurrected.
                if plan['source'] == store.node and row['state'] != 'uncertain':
                    raise ValueError('source outcome is not uncertain')
                for ident in plan['ids']:
                    key = store.db.execute('SELECT state,reservation FROM keys WHERE id=?', (ident,)).fetchone()
                    if key and key['state'] == 'reserved' and key['reservation'] == plan['tx']:
                        store._transition(ident, 'uncertain')
                count = store.db.execute("UPDATE grants SET state='uncertain',material=NULL "
                    "WHERE reservation=? AND state='ready'", (plan['tx'],)).rowcount
                store.db.execute("UPDATE deliveries SET state='uncertain' WHERE id=?", (plan['tx'],))
                return {'state': 'uncertain', 'retired': count}
        if operation == 'retire_relay' and set(payload) == {'tx'}:
            tx = payload['tx']
            if not isinstance(tx, str) or not 1 <= len(tx) <= 128:
                raise ValueError('invalid transaction')
            self.relay.quarantine(tx)
            with store.lock, store.db:
                # Ready orphan grants become unavailable, never delivered again.
                # Keep delivered/expired tombstones and consumed hop keys intact.
                count = store.db.execute("UPDATE grants SET state='uncertain',material=NULL "
                    "WHERE reservation=? AND source_key=? AND state='ready'",
                    (tx, 'relay:'+tx)).rowcount
            return {'retired': count}
        link = payload.get('link')
        if not isinstance(link, str) or link not in store.links:
            raise ValueError('unknown link')
        with store.lock, store.db:
            store._expire()
            if operation == 'uncertain_recent' and set(payload) == {'link'}:
                # Prioritize new quarantines even if the key itself is old and
                # sits behind thousands of available records in inventory order.
                rows = store.db.execute("SELECT k.id FROM events e JOIN keys k ON k.id=e.id "
                    "WHERE e.state='uncertain' AND k.state='uncertain' AND k.link=? "
                    "ORDER BY e.seq DESC LIMIT ?", (link, LIMIT)).fetchall()
                return {'ids': [r['id'] for r in rows]}
            if operation == 'page' and set(payload) == {'link', 'after'}:
                after = payload['after']
                if type(after) is not int or after < 0:
                    raise ValueError('invalid cursor')
                rows = store.db.execute("SELECT rowid,id,created FROM keys WHERE link=? "
                    "AND rowid>? AND state='available' ORDER BY rowid LIMIT ?",
                    (link, after, LIMIT)).fetchall()
                return {'rows': [{'cursor': r['rowid'], 'id': r['id'],
                                 'old': r['created'] <= time.time()-GRACE_SECONDS} for r in rows]}
            ids = payload.get('ids')
            if (set(payload) != {'link', 'ids'} or not isinstance(ids, list)
                    or not 1 <= len(ids) <= LIMIT
                    or any(not isinstance(i, str) or not 1 <= len(i) <= 128 for i in ids)):
                raise ValueError('invalid recovery IDs')
            if operation == 'states':
                result = {}
                for ident in ids:
                    row = store.db.execute('SELECT state FROM keys WHERE id=? AND link=?', (ident, link)).fetchone()
                    result[ident] = row['state'] if row else 'missing'
                return {'states': result}
            if operation == 'quarantine':
                count = 0
                for ident in ids:
                    row = store.db.execute('SELECT state,created FROM keys WHERE id=? AND link=?', (ident, link)).fetchone()
                    if row and row['state'] == 'available' and row['created'] <= time.time()-GRACE_SECONDS:
                        store._transition(ident, 'uncertain')
                        count += 1
                return {'quarantined': count}
        raise ValueError('unknown recovery operation')
