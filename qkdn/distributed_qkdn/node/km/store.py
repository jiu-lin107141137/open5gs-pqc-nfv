"""Synchronous KM composition and transactional, node-local SQLite lifecycle.

No key material is returned through status or cooperation RPC. SQLite contains
simulation secrets in plaintext; directory/file permissions restrict local access.
"""
import fcntl
import hmac
import json
import math
import os
from pathlib import Path
import sqlite3
import threading
import time


from distributed_qkdn.config.km import DEFAULT_POLICY, policy


class Store:
    def __init__(self, path, node, links, settings=None, clock=time.time):
        self.node, self.links, self.clock = node, links, clock
        self.policy = policy(settings or {})
        self.lock = threading.RLock()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lease = os.open(str(path) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.lease)
            raise ValueError('KM database is already in use')
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=DELETE')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS identity (node TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS rounds (id TEXT PRIMARY KEY, link TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS keys (
                id TEXT PRIMARY KEY, link TEXT NOT NULL, peer TEXT NOT NULL,
                material BLOB, bits INTEGER NOT NULL, metadata TEXT NOT NULL,
                created REAL NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL,
                reservation TEXT, reserved_until REAL);
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, id TEXT, state TEXT, recorded REAL);
            CREATE TABLE IF NOT EXISTS grants (
                id TEXT PRIMARY KEY, master TEXT NOT NULL, slave TEXT NOT NULL,
                material BLOB, expires REAL NOT NULL, state TEXT NOT NULL,
                source_key TEXT NOT NULL, reservation TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS keys_link_state ON keys(link,state);
            CREATE INDEX IF NOT EXISTS keys_expiry ON keys(expires);
            CREATE INDEX IF NOT EXISTS keys_reservation_expiry ON keys(state,reserved_until);
        ''')
        with self.db:
            existing = self.db.execute('SELECT node FROM identity').fetchone()
            if existing and existing['node'] != node:
                raise ValueError('database belongs to another node')
            self.db.execute('INSERT OR IGNORE INTO identity VALUES (?)', (node,))
            # Pending mutations never become usable merely because the process restarted.
            for row in self.db.execute("SELECT id FROM keys WHERE state IN ('candidate','prepared','reserved')").fetchall():
                self._transition(row['id'], 'uncertain')
            self.db.execute("UPDATE grants SET state='uncertain' WHERE state='pending'")
            self._expire()

    def _row(self, ident):
        row = self.db.execute('SELECT * FROM keys WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise ValueError('unknown key')
        return row

    def _transition(self, ident, state):
        self.db.execute('UPDATE keys SET state=? WHERE id=?', (state, ident))
        if state in ('consumed', 'expired'):
            self.db.execute('UPDATE keys SET material=NULL WHERE id=?', (ident,))
        self.db.execute('INSERT INTO events(id,state,recorded) VALUES (?,?,?)', (ident, state, self.clock()))

    def _expire(self):
        now = self.clock()
        for row in self.db.execute("SELECT id,state,expires,reserved_until FROM keys WHERE state NOT IN ('consumed','expired') AND (expires<=? OR (state='reserved' AND reserved_until<=?))", (now, now)).fetchall():
            if row['expires'] <= now:
                self._transition(row['id'], 'expired')
            elif row['state'] == 'reserved' and row['reserved_until'] <= now:
                self._transition(row['id'], 'uncertain')
        self.db.execute("UPDATE grants SET state='expired',material=NULL WHERE expires<=? AND state!='expired'", (now,))

    def expire(self):
        with self.lock, self.db:
            self._expire()

    def begin_round(self, link, session):
        with self.lock, self.db:
            if link not in self.links or self.db.execute('SELECT 1 FROM rounds WHERE id=?', (session,)).fetchone():
                raise ValueError('round replay or unknown link')
            self.db.execute('INSERT INTO rounds VALUES (?,?)', (session, link))

    def ingest(self, link, ident, material, metadata):
        if link not in self.links or not isinstance(material, bytes) or not material:
            raise ValueError('invalid QKD result')
        serialized = json.dumps(metadata, allow_nan=False, sort_keys=True)
        with self.lock, self.db:
            self._expire()
            old = self.db.execute('SELECT * FROM keys WHERE id=?', (ident,)).fetchone()
            if old:
                if old['link'] != link or old['material'] != material or old['metadata'] != serialized:
                    raise ValueError('conflicting QKD result')
                return  # Never reset lifecycle state on duplicate ingestion.
            round_row = self.db.execute('SELECT link FROM rounds WHERE id=?', (ident,)).fetchone()
            if not round_row or round_row['link'] != link:
                raise ValueError('unregistered round')
            used = self.db.execute("SELECT COALESCE(SUM(bits),0) FROM keys WHERE link=? AND state NOT IN ('consumed','expired')", (link,)).fetchone()[0]
            if used + len(material)*8 > self.policy['capacity_bits']:
                raise ValueError('KMA pool full')
            now = self.clock()
            self.db.execute('INSERT INTO keys VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (ident, link, self.links[link], material, len(material)*8, serialized,
                 now, now+self.policy['key_ttl_seconds'], 'candidate', None, None))
            self.db.execute('INSERT INTO events(id,state,recorded) VALUES (?,?,?)', (ident, 'candidate', now))

    def proof(self, ident):
        with self.lock:
            row = self._row(ident)
            if row['expires'] <= self.clock() or row['state'] not in ('candidate', 'prepared', 'available'):
                raise ValueError('key unavailable for synchronization')
            context = json.dumps([ident, row['link'], row['bits']], separators=(',', ':')).encode()
            return hmac.digest(row['material'], b'KMA-sync:' + context, 'sha256')[:16].hex()

    def prepare(self, link, ident, peer, proof):
        with self.lock, self.db:
            self._expire()
            row = self._row(ident)
            if row['link'] != link or row['peer'] != peer or not isinstance(proof, str) or not hmac.compare_digest(self.proof(ident), proof):
                raise ValueError('synchronization mismatch')
            if row['state'] == 'candidate':
                self._transition(ident, 'prepared')
            return {'state': self._row(ident)['state']}

    def activate(self, link, ident, peer):
        with self.lock, self.db:
            self._expire()
            row = self._row(ident)
            if row['link'] != link or row['peer'] != peer or row['state'] not in ('prepared', 'available'):
                raise ValueError('key not prepared')
            if row['state'] == 'prepared':
                self._transition(ident, 'available')
            return {'state': 'available'}

    def quarantine(self, ident):
        with self.lock, self.db:
            row = self._row(ident)
            if row['state'] not in ('consumed', 'expired', 'uncertain'):
                self._transition(ident, 'uncertain')

    def reserve(self, ident, transaction):
        if not isinstance(transaction, str) or not 0 < len(transaction) <= 128:
            raise ValueError('invalid transaction')
        with self.lock, self.db:
            self._expire()
            row = self._row(ident)
            if row['state'] == 'reserved' and row['reservation'] == transaction:
                return
            if row['state'] != 'available':
                raise ValueError('key not available')
            self.db.execute('UPDATE keys SET reservation=?,reserved_until=? WHERE id=?',
                            (transaction, self.clock()+self.policy['reservation_ttl_seconds'], ident))
            self._transition(ident, 'reserved')

    def consume(self, ident, transaction):
        with self.lock, self.db:
            self._expire()
            row = self._row(ident)
            if row['state'] != 'reserved' or row['reservation'] != transaction:
                raise ValueError('key not reserved by transaction')
            material = row['material']
            self._transition(ident, 'consumed')
            return material  # Local KM only; never serialize through cooperation RPC.

    def summary(self):
        with self.lock, self.db:
            self._expire()
            result = {link: {} for link in self.links}
            for row in self.db.execute('SELECT link,state,COUNT(*) AS count,SUM(bits) AS bits FROM keys GROUP BY link,state'):
                if row['link'] in result:
                    result[row['link']][row['state']] = {'count': row['count'], 'bits': row['bits']}
            return result

    def pool_status(self, link, horizon_seconds=None):
        """horizon_seconds given: deliverable_bits counts available material that
        still has more than that many seconds left. Keys inside the delivery
        window are 'available' but enc_keys no longer hands them out, so the
        generator must not treat them as stock (2026-11-27 trial outage)."""
        if link not in self.links:
            raise ValueError('unknown link')
        if horizon_seconds is not None and (type(horizon_seconds) not in (int, float)
                or not math.isfinite(horizon_seconds)
                or not 0 <= horizon_seconds < self.policy['key_ttl_seconds']):
            raise ValueError('invalid pool horizon')
        with self.lock, self.db:
            self._expire()
            rows = self.db.execute('SELECT state,COALESCE(SUM(bits),0) AS bits FROM keys WHERE link=? GROUP BY state', (link,)).fetchall()
            counts = {row['state']: row['bits'] for row in rows}
            result = {'node': self.node, 'link': link, 'available_bits': counts.get('available', 0),
                      'used_bits': sum(n for state, n in counts.items() if state not in ('consumed', 'expired')),
                      'capacity_bits': self.policy['capacity_bits']}
            if horizon_seconds is not None:
                result['horizon_seconds'] = horizon_seconds
                result['deliverable_bits'] = self.db.execute(
                    "SELECT COALESCE(SUM(bits),0) FROM keys WHERE link=? AND state='available' AND expires>?",
                    (link, self.clock()+horizon_seconds)).fetchone()[0]
            return result

    def close(self):
        with self.lock:
            self.db.close()
            fcntl.flock(self.lease, fcntl.LOCK_UN)
            os.close(self.lease)


