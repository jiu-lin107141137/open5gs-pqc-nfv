import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
import pytest
pytest.importorskip('cryptography')
from cryptography.exceptions import InvalidTag
from qkdn_simulator.chat.client import encrypt,decrypt


def test_chat_authenticated_encryption():
    key=os.urandom(32)
    message=encrypt(key,'hello','chat:alice','chat:bob',str(uuid.uuid4()))
    assert decrypt(key,message)=='hello'
    assert 'hello' not in json.dumps(message)
    for field,value in [('receiver','other'),('sender','other'),('key_ID',str(uuid.uuid4()))]:
        with pytest.raises(InvalidTag):decrypt(key,dict(message,**{field:value}))
    import base64
    cipher=bytearray(base64.b64decode(message['ciphertext']));cipher[0]^=1
    with pytest.raises(InvalidTag):decrypt(key,dict(message,ciphertext=base64.b64encode(cipher).decode()))


def test_independent_chat_parties():
    root=Path(__file__).resolve().parents[1]
    result=subprocess.run([sys.executable,'tests/chat_scenario.py'],cwd=root,
        env=dict(os.environ,OPENSSL_CONF=str(root/'qkdn_simulator/gateway/openssl.cnf')),
        capture_output=True,text=True,timeout=45)
    assert result.returncode==0,result.stdout+'\n'+result.stderr


def test_dashboard_exports_new_session_bundles():
    import tempfile
    import signal
    root=Path(__file__).resolve().parents[1]
    async def run():
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/'nested'/'session'
            proc=await asyncio.create_subprocess_exec(sys.executable,'-m','qkdn_simulator.dashboard',
                '--key-delivery','--duration','30','--port','0','--session-dir',str(directory),
                cwd=root,env=dict(os.environ,OPENSSL_CONF=str(root/'qkdn_simulator/gateway/openssl.cnf')),
                stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            try:
                for _ in range(3):
                    line=await asyncio.wait_for(proc.stdout.readline(),15)
                    if b'Chat bundles ready' in line:break
                else:raise AssertionError('bundles were not exported')
                for name in ('alice','bob'):
                    config=json.loads((directory/name/'client.json').read_text())
                    assert config['principal']=='chat:'+name and config['kme_port']>0
                    assert (directory/name/'identity.key').stat().st_mode&0o077==0
                proc.send_signal(signal.SIGINT)
                _,errors=await asyncio.wait_for(proc.communicate(),10)
                assert proc.returncode==0,errors.decode()
            finally:
                if proc.returncode is None:
                    proc.kill();await proc.wait()
    asyncio.run(run())


def test_chat_key_failure_messages_are_sanitized():
    from qkdn_simulator.chat.client import key_error
    assert 'no route' in key_error(503, {'message':'no relay route with sufficient synchronized keys'})
    assert 'uncertain' in key_error(503, {'message':'relay outcome unavailable; reserved keys will not be reused'})
    assert 'secret' not in key_error(503, {'message':'secret'})
    assert 'HTTP 503' in key_error(503, {'message':{}})
