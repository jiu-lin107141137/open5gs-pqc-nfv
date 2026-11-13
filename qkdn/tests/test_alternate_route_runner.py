import importlib.util
from pathlib import Path
import sys

import pytest
from distributed_qkdn.config import load

spec=importlib.util.spec_from_file_location('alternate_route_runner',
    Path(__file__).resolve().parents[1]/'scripts/test_docker_alternate_route.py')
module=importlib.util.module_from_spec(spec)
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
try:spec.loader.exec_module(module)
finally:sys.path.pop(0)


def test_diamond_config_has_independent_paths_and_unique_listeners():
    config=load(Path(__file__).resolve().parents[1]/'distributed_qkdn/config/diamond_example.json')
    assert {n['id'] for n in config['nodes']}=={'A','B','C','D'}
    assert [(l['id'],l['tx'],l['rx']) for l in config['links']]==[
        ('AB','A','B'),('BC','B','C'),('AD','A','D'),('DC','D','C')]
    assert [s['node'] for s in config['saes']]==['A','C']


def test_readiness_requires_exact_paired_ids_on_selected_path():
    pools={'A':{'AB':['ab1','ab2'],'AD':['ad1','ad2']},'B':{'AB':['ab1','ab2'],'BC':['bc1']},
           'C':{'BC':['bc1'],'DC':['dc1']},'D':{'AD':['ad1','ad2'],'DC':['dc1']}}
    assert module.paired_ready(pools,['A','B','C'])
    assert module.paired_ready(pools,['A','D','C'])
    pools['D']['AD']=['unpaired']
    assert not module.paired_ready(pools,['A','D','C'])
    assert module.paired_ready(pools,['A','B','C'])


def test_audit_rejects_wrong_or_incomplete_route():
    record={'state':'done','plan':{'nodes':['A','D','C'],'links':['AD','DC']}}
    module.check_plan(record,['A','D','C'])
    with pytest.raises(module.TestFailure):module.check_plan(record,['A','B','C'])
    record['state']='uncertain'
    with pytest.raises(module.TestFailure):module.check_plan(record,['A','D','C'])
