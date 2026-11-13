"""Synchronous KSA component."""
class KSA:
    """Durable application-grant boundary; remote SAE delivery is not enabled yet."""
    def __init__(self, store):
        self.store = store
        self.delivery = None

    def get_keys(self, caller, peer, number=1, size=256):
        if self.delivery is None:
            raise ValueError("delivery disabled")
        return self.delivery.get_keys(caller, peer, number, size)

    def retrieve_keys(self, caller, peer, ids):
        if self.delivery is None:
            raise ValueError("delivery disabled")
        return self.delivery.retrieve_batch(caller, peer, ids)

    def create_grant(self, ident, key_id, transaction, master, slave):
        """Local-only atomic consumption and grant creation; SAE policy comes later."""
        if any(not isinstance(v, str) or not 0 < len(v) <= 128 for v in (ident, master, slave, transaction)) or master == slave:
            raise ValueError('invalid application grant')
        store = self.store
        with store.lock, store.db:
            store._expire()
            existing = store.db.execute('SELECT * FROM grants WHERE id=?', (ident,)).fetchone()
            if existing:
                if (existing['source_key'], existing['reservation'], existing['master'], existing['slave']) != (key_id, transaction, master, slave):
                    raise ValueError('conflicting grant')
                return
            row = store._row(key_id)
            if row['state'] != 'reserved' or row['reservation'] != transaction:
                raise ValueError('grant requires reserved key')
            store.db.execute('INSERT INTO grants VALUES (?,?,?,?,?,?,?,?)',
                (ident, master, slave, row['material'], row['expires'], 'ready', key_id, transaction))
            store._transition(key_id, 'consumed')

    def retrieve(self, ident, master, slave):
        """Local-only one-time retrieval. A lost response is never auto-reissued."""
        store = self.store
        with store.lock, store.db:
            store._expire()
            row = store.db.execute('SELECT * FROM grants WHERE id=?', (ident,)).fetchone()
            if not row or row['state'] != 'ready' or (row['master'], row['slave']) != (master, slave):
                raise ValueError('grant unavailable')
            store.db.execute("UPDATE grants SET state='delivered',material=NULL WHERE id=?", (ident,))
            return row['material']

    def status(self):
        with self.store.lock, self.store.db:
            self.store._expire()
            return {'delivery_enabled': self.delivery is not None, 'grants': {
                row['state']: row['n'] for row in self.store.db.execute('SELECT state,COUNT(*) AS n FROM grants GROUP BY state')}}


