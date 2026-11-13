import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

spec = importlib.util.spec_from_file_location('relay_expiry_runner',
    Path(__file__).resolve().parents[1]/'scripts/test_docker_relay_expiry.py')
module = importlib.util.module_from_spec(spec)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
try: spec.loader.exec_module(module)
finally: sys.path.pop(0)


def test_readiness_requires_matching_ids_at_both_hops():
    inventories = {'A': {'AB': ['a','b']}, 'B': {'AB': ['a','b'],'BC':['c']}, 'C': {'BC':['c']}}
    assert module.paired_inventory_ready(inventories)
    inventories['C']['BC'] = ['different']
    assert not module.paired_inventory_ready(inventories)


def test_any_503_is_not_proof_the_delay_hook_ran():
    with pytest.raises(module.TestFailure, match='relay_no_paired_route'):
        module.validate_failed_forward({'result': {'code': 'relay_no_paired_route'}})
    module.validate_failed_forward({'result': {'code': 'relay_outcome_uncertain'}})


@pytest.mark.parametrize('interrupt',[False,True])
def test_short_lifetime_inventory_refresh_restores_both_links(interrupt):
    calls=[]
    class Runner:
        def checked(self,*args): calls.append(args)
    def wait(seconds):
        assert seconds==12.25
        if interrupt: raise KeyboardInterrupt
    if interrupt:
        with pytest.raises(KeyboardInterrupt): module.prepare_inventory(Runner(),wait)
    else: module.prepare_inventory(Runner(),wait)
    controls=[(args[args.index('--link-id')+1],args[-1]) for args in calls if 'control-link' in args]
    assert controls==[('AB','pause'),('BC','pause'),('AB','resume'),('BC','resume')]
    rounds=[args[-1] for args in calls if 'run-link' in args]
    assert rounds==([] if interrupt else ['AB','AB','BC'])


def test_delay_wrapper_records_rejected_attempt_after_expiry(tmp_path):
    marker = tmp_path/'marker.json'
    prelude = '''
import json, os, threading, time
from types import SimpleNamespace
from distributed_qkdn.node.km.relay import Relay
import distributed_qkdn.deployment.__main__ as deployment
clock = [100.]
time.time = lambda: clock[0]
time.sleep = lambda seconds: clock.__setitem__(0, clock[0]+seconds)
def reject(*args): raise RuntimeError('expired')
Relay.call = reject
store = SimpleNamespace(lock=threading.Lock(),
    db=SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: [json.dumps({'ids':[['pad']]})])),
    _row=lambda ident: {'expires':100.5})
def main(args): Relay.call(SimpleNamespace(node='B',store=store),'C','forward',{'tx':'test-tx'})
deployment.main = main
'''
    import os
    result = subprocess.run([sys.executable,'-c',prelude+module.WRAPPER],capture_output=True,
        timeout=10,env={**os.environ,'QKDN_EXPIRY_MARKER':str(marker)})
    assert result.returncode != 0
    assert json.loads(marker.read_text()) == {'tx':'test-tx','attempted_after_expiry':True,'rejected':True}
