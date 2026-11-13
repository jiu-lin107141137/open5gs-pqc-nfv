"""Synchronous KMA component."""
class KMA:
    def __init__(self, store):
        self.store = store

    def begin_round(self, link, session):
        self.store.begin_round(link, session)

    def ingest(self, link, ident, material, metadata):
        self.store.ingest(link, ident, material, metadata)

    def synchronize(self, link, ident, peer, client):
        try:
            proof = self.store.proof(ident)
            payload = {'link': link, 'key_id': ident, 'proof': proof}
            client.request(peer, 'kma', 'prepare', payload)
            self.store.prepare(link, ident, peer, proof)
            client.request(peer, 'kma', 'activate', {'link': link, 'key_id': ident})
            self.store.activate(link, ident, peer)
            return 'available'
        except (OSError, RuntimeError, ValueError):
            self.store.quarantine(ident)
            return 'uncertain'


