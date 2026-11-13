"""Synchronous KMControl component."""
class KMControl:
    def __init__(self, store):
        self.store = store
        self.running = False

    def status(self):
        return {'node_id': self.store.node, 'running': self.running}


