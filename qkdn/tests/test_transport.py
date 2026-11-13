import asyncio
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

import pytest
from qkdn_simulator.communication import framing
from qkdn_simulator.security.tls import TLSBlocked, server_hello_group


def test_frames_fragmentation_and_coalescing():
    async def run():
        reader=asyncio.StreamReader()
        first=framing.encode({'id':'one','payload':{'x':1}})
        second=framing.encode({'id':'two'})
        async def feed():
            for b in first:
                reader.feed_data(bytes([b]))
                await asyncio.sleep(0)
            reader.feed_data(second)
        task=asyncio.create_task(feed())
        assert (await framing.read(reader))['id']=='one'
        assert (await framing.read(reader))['id']=='two'
        await task
    asyncio.run(run())


@pytest.mark.parametrize('body',[b'[]',b'{"x":1,"x":2}',b'{"x":NaN}',b'bad',b'\xff'])
def test_invalid_json_frames(body):
    async def run():
        reader=asyncio.StreamReader();reader.feed_data(struct.pack('!I',len(body))+body)
        with pytest.raises(framing.ProtocolError):await framing.read(reader)
    asyncio.run(run())


def test_frame_bounds_and_deadline():
    async def run():
        reader=asyncio.StreamReader();reader.feed_data(struct.pack('!I',framing.MAX_FRAME+1))
        with pytest.raises(framing.ProtocolError):await framing.read(reader)
        with pytest.raises(asyncio.TimeoutError):await framing.read(asyncio.StreamReader(),.01)
        with pytest.raises(framing.ProtocolError):framing.encode({'payload':'x'*framing.MAX_FRAME})
    asyncio.run(run())


def test_pqc_integration():
    root=Path(__file__).resolve().parents[1]
    env=dict(os.environ,OPENSSL_CONF=str(root/'qkdn_simulator/gateway/openssl.cnf'),PYTHONPATH=str(root))
    result=subprocess.run([sys.executable,str(root/'tests/pqc_scenario.py')],env=env,cwd=root,
                          capture_output=True,text=True,timeout=40)
    assert result.returncode==0, result.stdout+'\n'+result.stderr
    report=json.loads(result.stdout)
    assert report['mutual_pqc'] and report['openssl_interoperability']
    assert report['negative_cases']>=6
    assert report['replay_exactly_once'] and report['mixed_simulation']


def test_shared_proxy_integration():
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, OPENSSL_CONF=str(root/'qkdn_simulator/gateway/openssl.cnf'), PYTHONPATH=str(root))
    result = subprocess.run([sys.executable, '-m', 'qkdn_simulator.experiments.shared_proxy'],
                            env=env, cwd=root, capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stdout+'\n'+result.stderr
    report = json.loads(result.stdout)
    assert report['transport']['node_services'] == 2
    assert report['destination_rejection'] and report['wrong_certificate_rejection']
    assert report['reconnect'] and report['proxy_stopped']
    for handshakes in report['handshakes'].values():
        assert handshakes
        for evidence in handshakes:
            assert evidence['group'] == 'X25519MLKEM768'
            assert evidence['peer_signature'] == evidence['local_signature'] == 'ML-DSA-65'


def test_acquisition_sessions_isolate_slow_link():
    root=Path(__file__).resolve().parents[1]
    result=subprocess.run([sys.executable,'tests/acquisition_scenario.py'],cwd=root,
        env=dict(os.environ,OPENSSL_CONF=str(root/'qkdn_simulator/gateway/openssl.cnf')),
        capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+'\n'+result.stderr
