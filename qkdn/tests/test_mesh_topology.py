import hashlib
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from distributed_qkdn.config import load
from distributed_qkdn.manager.relay import RelayController
from distributed_qkdn.node.km import KeyManager
from distributed_qkdn.node.km.delivery import Delivery
from distributed_qkdn.node.km.relay import Relay

spec=importlib.util.spec_from_file_location('mesh_runner',
    Path(__file__).resolve().parents[1]/'scripts/test_docker_mesh.py')
module=importlib.util.module_from_spec(spec)
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
try:spec.loader.exec_module(module)
finally:sys.path.pop(0)


def topology():
    return load(Path(__file__).resolve().parents[1]/'distributed_qkdn/config/mesh8_example.json')


def test_eight_node_topology_and_longer_path_accounting():
    config=topology()
    assert len(config['nodes'])==8 and len(config['links'])==12
    assert {s['node'] for s in config['saes']}=={'A','H'}
    assert config['km']['capacity_bits']==160000000
    assert [module.expected_local_blocks(i,5) for i in range(5)]==[2,3,2,2,1]
    link=config['links'][0]
    pools={link['tx']:{link['id']:['one','two']},link['rx']:{link['id']:['one','two']}}
    assert module.paired(pools,[link])
    pools[link['rx']][link['id']]=['different']
    assert not module.paired(pools,[link])


@pytest.mark.parametrize('offline',[False,True])
def test_longer_relay_matches_endpoints_and_routes_around_b(tmp_path,offline):
    config=topology()
    links,saes=config['links'],config['saes']
    kms,relays={},{}
    controller=None
    class Client:
        def __init__(self,source,target):self.source,self.target=source,target
        def request(self,target,rp,operation,payload):
            if target=='controller':return controller.request(self.source,payload)
            if offline and target=='B':raise ConnectionError('offline B')
            return relays[target].peer(self.source,operation,payload)
        def shutdown(self):pass
    try:
        for node in 'ABCDEFGH':
            peers={l['id']:l['rx'] if l['tx']==node else l['tx'] for l in links if node in (l['tx'],l['rx'])}
            km=KeyManager(tmp_path/(node+'.db'),node,peers)
            kms[node]=km
            for link,peer in peers.items():
                for index in range(4):
                    ident=link+str(index)
                    km.store.begin_round(link,ident)
                    km.store.ingest(link,ident,hashlib.sha256(ident.encode()).digest(),{})
                    km.store.prepare(link,ident,peer,km.store.proof(ident))
                    km.store.activate(link,ident,peer)
            delivery=Delivery(km,node,saes,links,lambda target,source=node:Client(source,target))
            relays[node]=Relay(delivery,'controller',lambda source=node:Client(source,'controller'))
        controls={l['id']:SimpleNamespace(record={'mode':'running','pending':None,'blocked':False}) for l in links}
        controller=RelayController(config,tmp_path,lambda target:Client('controller',target),controls)
        result=kms['A'].ksa.get_keys('SAE-A','SAE-H')
        ids=[key['key_ID'] for key in result['keys']]
        assert kms['H'].ksa.retrieve_keys('SAE-H','SAE-A',ids)==result
        assert controller.status()['plan']['nodes']==(module.BACKUP if offline else module.PRIMARY)
        consumed=sum(row[0] for km in kms.values() for row in km.store.db.execute("SELECT COUNT(*) FROM keys WHERE state='consumed'"))
        assert consumed==10
        assert all(km.ksa.status()['grants']=={} for node,km in kms.items() if node not in ('A','H'))
    finally:
        for km in kms.values():km.store.close()
