import importlib.util
import json
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location('mesh_stress',Path(__file__).resolve().parents[1]/'scripts/stress_docker_mesh.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def deployment(tmp_path):
    compose=tmp_path/'compose.json'
    compose.write_text(json.dumps({'name':'qkdn-mesh8'}))
    folder=tmp_path/'bundles/manager-controller'
    folder.mkdir(parents=True)
    (folder/'deployment.json').write_text(json.dumps({'links':[]}))
    return compose


def test_stages_continue_after_failures_without_retry_and_save_metadata(tmp_path):
    calls=[]
    def execute(compose,requests,concurrency,interval,**kwargs):
        calls.append((requests,concurrency,interval))
        return {'status':'completed','matched_deliveries':requests-1,'failed_or_uncertain':1,
                'failure_reasons':{'relay_no_paired_route':1}}
    output=tmp_path/'reports'
    result=module.run(deployment(tmp_path),output,[(10,2),(20,4)],execute=execute)
    assert calls==[(10,2,0),(20,4,0)]
    assert result['status']=='completed_with_failures'
    assert len(list(output.glob('stage-*.json')))==2
    assert json.loads((output/'summary.json').read_text())==result


def test_prefill_timeout_stops_later_stages(tmp_path):
    calls=[]
    def execute(*args,**kwargs):
        calls.append(1)
        return {'status':'prefill_timeout','attempted':0,'failed_or_uncertain':0}
    result=module.run(deployment(tmp_path),tmp_path/'reports',[(10,2),(20,4)],execute=execute)
    assert len(calls)==1 and result['status']=='stopped_before_requests'


def test_stage_limits():
    for counts,concurrency in [([10,20],[4]),([10001],[4]),([10],[17])]:
        with pytest.raises(ValueError):module.stages(counts,concurrency)
