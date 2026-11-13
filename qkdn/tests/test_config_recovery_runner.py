import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

spec=importlib.util.spec_from_file_location('config_recovery_runner',
    Path(__file__).resolve().parents[1]/'scripts/test_docker_config_recovery.py')
module=importlib.util.module_from_spec(spec)
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
try: spec.loader.exec_module(module)
finally: sys.path.pop(0)


def test_status_agreement_rejects_blocked_and_mismatched_endpoints():
    record={'mode':'running','pending':None,'blocked':False,'version':2}
    status={'controller':{'desired_links':{'AB':record}},
            'A':{'link_control':{'AB':dict(record)}},'B':{'link_control':{'AB':dict(record)}}}
    assert module.agreed(status)==record
    status['B']['link_control']['AB']['version']=1
    with pytest.raises(module.TestFailure): module.agreed(status)
    record['blocked']=True
    with pytest.raises(module.TestFailure): module.agreed(status)


def test_wrapper_records_activation_before_interrupting(tmp_path):
    marker=tmp_path/'marker.json'
    prelude='''
from types import SimpleNamespace
from distributed_qkdn.node.control.links import EndpointControl
import distributed_qkdn.deployment.__main__ as deployment
EndpointControl.command=lambda *args: {'version':2,'blocked':True}
def main(args):
    EndpointControl.command(SimpleNamespace(session=SimpleNamespace(link={'id':'AB'})),'activate',{})
deployment.main=main
'''
    result=subprocess.run([sys.executable,'-c',prelude+module.WRAPPER],capture_output=True,timeout=10,
                          env={**os.environ,'QKDN_CONFIG_MARKER':str(marker)})
    assert result.returncode!=0
    assert json.loads(marker.read_text())=={'version':2,'blocked':True}
