"""Real handshake tests in a process configured before importing ssl."""
import asyncio
import base64
import json
from pathlib import Path
import ssl
import tempfile
from qkdn_simulator import LinkConfig, NodeConfig, SimulationConfig, SimulationController
from qkdn_simulator.communication import framing
from qkdn_simulator.communication.connections import RPCClient, RPCError, close_writer
from qkdn_simulator.communication.protocols.runtime import TCPRuntime
from qkdn_simulator.gateway.certificates import generate
from qkdn_simulator.security.tls import TLSBlocked


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        pki=Path(tmp)/'pki';generate(pki,['node:A','node:B','node:C','outsider'])
        transport=TCPRuntime(pki)
        sim=SimulationController(SimulationConfig(tuple(NodeConfig(n) for n in 'ABC'),(
            LinkConfig('AB','A','B',engine='protocol'),LinkConfig('BC','B','C',secret_key_rate_bps=4096))),transport)
        await sim.run(.25)
        assert transport.messages['Kq-1']>0 and transport.messages['Qdist']>0
        assert transport.summary()['connections']==7  # three control + four link-acquisition sessions
        for evidence in transport.server.handshakes:
            assert evidence['group']=='X25519MLKEM768'
            assert evidence['peer_signature']==evidence['local_signature']=='ML-DSA-65'
            assert evidence['version']=='TLSv1.3'
        assert not sim.running and not transport.server.clients
        a=await sim.network.nodes['A'].key_manager.kma.key_store.records()
        b=await sim.network.nodes['B'].key_manager.kma.key_store.records()
        assert a and {k.key_id:k.key_material for k in a}=={k.key_id:k.key_material for k in b if k.link_id=='AB'}
        assert all(not k.synchronized for k in a)
        assert sim.network.links['AB'].engine.last_statistics['authentication_simulated']==0

        # Repeated shutdowns at different frame/ACK phases must stay bounded.
        for duration in (.01,.025,.04,.055,.07,.085,.10,.115):
            trial_transport=TCPRuntime(pki)
            trial=SimulationController(sim.config,trial_transport)
            await asyncio.wait_for(trial.run(duration),3)
            assert not trial_transport.server.clients and all(t.done() for t in trial._tasks)

        # Isolated fresh runtime to test RPC outcomes without simulation workers.
        runtime=TCPRuntime(pki)
        fresh=SimulationController(SimulationConfig((NodeConfig('A'),NodeConfig('B')),(LinkConfig('AB','A','B'),)))
        await runtime.start(fresh.network)
        client=runtime.clients['node:A']
        try:
            for point in ('Kx-1','Kx-2'):
                assert (await client.request('node:B',point,'status',{}))['procedures']=='deferred'
            old=client.connections
            await client.close()
            await client.request('node:A','Kq-2','status',{})
            assert client.connections==old+1
            try:await client.request('node:B','Kq-1','acquire',{})
            except RPCError:pass
            else:raise AssertionError('cross-node acquisition accepted')
            try:await client.request('node:B','Kx-1','relay',{})
            except RPCError:pass
            else:raise AssertionError('later milestone procedure accepted')

            # Identical request retried after dropping the acknowledgement executes once.
            identity=runtime._identity('node:A',['gateway'])
            async def connect(ctx=None, hostname='gateway.local'):
                return await asyncio.open_connection('127.0.0.1',runtime.server.port,
                    ssl=ctx or identity.context,server_hostname=hostname,ssl_handshake_timeout=1)
            payload={'link':'AB','id':'retry-once','timestamp':1.0,
                     'material':base64.b64encode(b'x'*32).decode(),'metadata':{}}
            req={'v':1,'session':'retry-session','seq':0,'id':'retry-id','src':'node:A','dst':'node:A',
                 'rp':'Kq-1','op':'acquire','payload':payload}
            r,w=await connect();identity.verify(w);w.write(framing.encode(req));await w.drain()
            await asyncio.sleep(.02);await close_writer(w)
            r,w=await connect();w.write(framing.encode(req));await w.drain()
            response=await framing.read(r);assert response['ok']
            assert fresh.network.nodes['A'].key_manager.kma.acquired_blocks==1
            req['payload']['timestamp']=2.0
            w.write(framing.encode(req));await w.drain();assert await asyncio.wait_for(r.read(),1)==b''
            await close_writer(w)

            negative=2
            # A valid ML-DSA identity is still not authorized if absent from pins.
            outsider=RPCClient('outsider',runtime._identity('outsider',['gateway']),runtime.server.port,timeout=.3)
            try:await outsider.request('node:A','Kq-2','status',{})
            except RPCError:negative+=1
            else:raise AssertionError('unregistered identity accepted')
            finally:await outsider.close()

            # Valid certificate claiming another node is rejected by envelope binding.
            r,w=await connect();req['session']='spoof';req['src']='node:B'
            w.write(framing.encode(req));await w.drain();assert await asyncio.wait_for(r.read(),1)==b''
            negative+=1;await close_writer(w)
            # Client-side hostname verification and classical-only group rejection.
            for context,host in [(runtime._identity('node:A',['gateway']).context,'wrong.local'),
                                 (runtime._identity('node:A',['gateway']).context,'gateway.local')]:
                if host=='gateway.local':context.set_ecdh_curve('prime256v1')
                try:
                    r,w=await connect(context,host)
                    await close_writer(w)
                except (ssl.SSLError,ConnectionError):negative+=1
                else:raise AssertionError('invalid TLS policy accepted')
            # Missing client certificate: handshake may appear complete client-side
            # before receiving the server's TLS 1.3 fatal alert.
            context=ssl.create_default_context(cafile=str(pki/'ca.crt'))
            try:
                r,w=await connect(context)
                try:
                    assert await asyncio.wait_for(r.read(),1)==b''
                finally:await close_writer(w)
            except (ssl.SSLError,ConnectionError):pass
            negative+=1

            # Bounded admission and uncertain request timeout must not re-execute.
            calls = 0
            original_handler = runtime.server.handler
            async def delayed(principal, request):
                nonlocal calls
                if request['op'] == 'slow':
                    calls += 1
                    await asyncio.sleep(1)
                    return {}
                return await original_handler(principal, request)
            runtime.server.handler = delayed
            runtime.server.timeout = .1
            slow = RPCClient('node:A',runtime._identity('node:A',['gateway']),runtime.server.port,
                             timeout=.15,max_pending=1)
            pending = asyncio.create_task(slow.request('node:A','Kq-2','slow',{}))
            await asyncio.sleep(.03)
            try:await slow.request('node:A','Kq-2','status',{})
            except RPCError as exc:assert 'bound' in str(exc)
            else:raise AssertionError('unbounded client admission')
            try:await pending
            except RPCError:pass
            else:raise AssertionError('timeout did not fail closed')
            assert calls == 1 and slow.failed
            await slow.close()
            runtime.server.handler = original_handler
            runtime.server.timeout = 5

            # OpenSSL CLI independently verifies server certificate/group/signature.
            manifest=runtime.identities;stem=manifest['node:A']
            proc=await asyncio.create_subprocess_exec('openssl','s_client','-connect',f'127.0.0.1:{runtime.server.port}',
                '-servername','gateway.local','-verify_hostname','gateway.local','-verify_return_error',
                '-CAfile',str(pki/'ca.crt'),'-cert',str(pki/(stem+'.crt')),'-key',str(pki/(stem+'.key')),
                '-tls1_3','-groups','X25519MLKEM768','-sigalgs','mldsa65','-brief',
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            out,err=await asyncio.wait_for(proc.communicate(b''),5)
            evidence=(out+err).decode()
            assert proc.returncode==0,evidence
            assert 'TLSv1.3' in evidence and 'X25519MLKEM768' in evidence and 'Signature type: mldsa65' in evidence and 'Verification: OK' in evidence,evidence
            # A classical-only CertificateVerify offer cannot authenticate.
            proc = await asyncio.create_subprocess_exec('openssl','s_client','-connect',f'127.0.0.1:{runtime.server.port}',
                '-CAfile',str(pki/'ca.crt'),'-cert',str(pki/(stem+'.crt')),'-key',str(pki/(stem+'.key')),
                '-tls1_3','-groups','X25519MLKEM768','-sigalgs','rsa_pss_rsae_sha256',
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            rejected_out,rejected_err=await asyncio.wait_for(proc.communicate(b''),5)
            assert proc.returncode != 0
            negative += 1
            print(json.dumps({'mutual_pqc':True,'mixed_simulation':True,'negative_cases':negative,
                              'replay_exactly_once':True,'openssl_interoperability':True,
                              'openssl_evidence':evidence}))
        finally:await runtime.close()


asyncio.run(asyncio.wait_for(main(), 20))
