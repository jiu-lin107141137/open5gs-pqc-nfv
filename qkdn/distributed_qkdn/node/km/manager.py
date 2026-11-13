"""Synchronous KeyManager component."""
from .store import Store
from .kma import KMA
from .ksa import KSA
from .control import KMControl

class KeyManager:
    def __init__(self, path, node, links, settings=None):
        self.store = Store(path, node, links, settings)
        self.kma, self.ksa, self.control = KMA(self.store), KSA(self.store), KMControl(self.store)

    def status(self):
        return {'kma': self.store.summary(), 'ksa': self.ksa.status(), 'control': self.control.status()}
