import importlib.util
from pathlib import Path
import threading
import json
from types import SimpleNamespace

from distributed_qkdn.clients.chat.client import KeyDeliveryError

spec = importlib.util.spec_from_file_location('mesh_load',
    Path(__file__).resolve().parents[1]/'scripts/load_docker_mesh.py')
load = importlib.util.module_from_spec(spec)
spec.loader.exec_module(load)


def test_concurrent_workload_counts_failures_without_retry_and_closes_workers():
    workers = []
    barrier = threading.Barrier(4)
    lock = threading.Lock()
    allocations = 0
    class Worker:
        def __init__(self, config):
            self.config = config
            self.closed = False
            self.first = True
            workers.append(self)
        def start(self): pass
        def close(self): self.closed = True
        def request(self, operation, ident=None):
            nonlocal allocations
            if operation == 'get':
                if self.first:
                    self.first = False
                    barrier.wait(timeout=5)
                with lock:
                    allocations += 1
                    index = allocations
                if index == 1:
                    raise KeyDeliveryError('failed', 'relay_admission_timeout')
                self.profile('sae_get_key_delivery', .01)
                return str(index), b'x'*32
            self.profile('sae_retrieve_key_delivery', .002)
            return ident, b'x'*32
    report = load.workload(Path('/test/compose.json'), 20, 4, 0, Worker)
    assert allocations == report['attempted'] == 20
    assert report['matched_deliveries'] == 19
    assert report['failed_or_uncertain'] == 1
    assert report['allocation_key_latency']['count'] == 19
    assert report['retrieval_key_latency']['count'] == 19
    assert len(workers) == 8 and all(w.closed for w in workers)


def test_inventory_matches_ids_and_reports_unavailable_without_leaking_ids(monkeypatch):
    from mesh_inventory import Inventory, ready
    def run(args, **kwargs):
        node=args[-3]
        ids=['left','shared'] if node=='A' else ['shared','right']
        return SimpleNamespace(returncode=0,stdout=json.dumps({'AB':{'eligible':2,'ids':ids}}))
    monkeypatch.setattr('mesh_inventory.subprocess.run',run)
    snapshot=Inventory(Path('/compose.json'),{'links':[{'id':'AB','tx':'A','rx':'B'}]}).snapshot()
    assert snapshot['links']['AB']['paired_blocks']==1
    assert not ready(snapshot,2)
    assert 'shared' not in json.dumps(snapshot)
    monkeypatch.setattr('mesh_inventory.subprocess.run',lambda *a,**k:SimpleNamespace(returncode=1))
    snapshot=Inventory(Path('/compose.json'),{'links':[{'id':'AB','tx':'A','rx':'B'}]}).snapshot()
    assert snapshot['links']['AB']['status']=='endpoint_metadata_unavailable'
    assert not ready(snapshot,2)


def test_prefill_timeout_does_not_allocate_and_closes_workers():
    workers=[]
    class Worker:
        def __init__(self,config):workers.append(self)
        def start(self):pass
        def close(self):self.closed=True
        def request(self,*args):raise AssertionError('must not allocate')
    class Inventory:
        def snapshot(self):return {'links':{'AB':{'status':'endpoint_metadata_unavailable'}}}
    report=load.workload(Path('/compose.json'),20,2,0,Worker,Inventory(),128,0)
    assert report['status']=='prefill_timeout' and report['attempted']==0
    assert all(w.closed for w in workers)
