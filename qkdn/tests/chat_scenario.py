import asyncio
import json
from pathlib import Path
import sys
import tempfile
from qkdn_simulator import SimulationController
from qkdn_simulator.dashboard.__main__ import demo_config
from qkdn_simulator.gateway.certificates import generate
from qkdn_simulator.communication.protocols.key_runtime import KeyDeliveryRuntime
from qkdn_simulator.chat.bundles import export


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        config=demo_config();pki=Path(tmp)/'pki'
        generate(pki,['node:'+n.node_id for n in config.nodes]+['chat:alice','chat:bob'])
        runtime=KeyDeliveryRuntime(pki,{'chat:alice':'Alice','chat:bob':'Bob'},etsi_bind='0.0.0.0')
        sim=SimulationController(config,runtime)
        workers=[]
        async with sim:
            # No simulated SAE workload or API demand: generation must become
            # usable through background authenticated synchronization alone.
            async def ready():
                for supply in runtime.supplies.values():
                    pools = await supply.store.link_summaries()
                    if any(p['available_keys'] < 2 for p in pools.values()):
                        return False
                return True
            async def wait_ready():
                while not await ready():
                    await asyncio.sleep(.1)
            await asyncio.wait_for(wait_ready(), 10)
            assert all(row['errors']==0 for row in runtime.sync_status.values())
            export(runtime,Path(tmp)/'clients','127.0.0.1')
            for name in ('alice','bob'):
                files={p.name for p in (Path(tmp)/'clients'/name).iterdir()}
                assert files=={'identity.crt','identity.key','peer.crt','kme.crt','ca.crt','client.json'}
                proc=await asyncio.create_subprocess_exec(sys.executable,'tests/chat_party_worker.py',
                    str(Path(tmp)/'clients'/name),name,stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                workers.append(proc)
            try:
                ports=[json.loads(await asyncio.wait_for(p.stdout.readline(),10))['port'] for p in workers]
                await asyncio.sleep(1)
                for i,p in enumerate(workers):
                    p.stdin.write((json.dumps({'peer_port':ports[1-i]})+'\n').encode())
                    await p.stdin.drain()
                for p in workers:
                    out,err=await asyncio.wait_for(p.communicate(),25)
                    assert p.returncode==0, err.decode()
                    assert json.loads(out)=={'received':1,'sent':1}
                rows=runtime.summary()['sae_requests']
                assert sum(r['keys'] for r in rows if r['operation']=='enc_keys')==2
                assert sum(r['keys'] for r in rows if r['operation']=='dec_keys')==2
                assert all(r['kind']=='external chat' for r in rows)
                # A real failed key request must notify both authenticated parties.
                from qkdn_simulator.chat.client import ChatParty, KeyRequestError
                from qkdn_simulator.dashboard.pool_control import limit_link
                for link in ('Q01','Q04','Q06'):
                    await limit_link(runtime,'Alice',link,0)
                events_a,events_b=[],[]
                alice=ChatParty(Path(tmp)/'clients'/'alice',events_a.append,listen_port=0)
                bob=ChatParty(Path(tmp)/'clients'/'bob',events_b.append,listen_port=0)
                try:
                    await alice.start();await bob.start()
                    alice.config['peer_port']=bob.port
                    try:
                        await alice.send('must not be transmitted')
                    except KeyRequestError:
                        pass
                    else:
                        raise AssertionError('expected key allocation failure')
                    assert any('no route' in e.get('error','') for e in events_a)
                    assert any('message was not sent' in e.get('error','') for e in events_b)
                    assert not any('plaintext' in e for e in events_a+events_b)
                    assert runtime.supplies['Alice'].relay.summary()['events'][-1]['stage']=='discovery'
                finally:
                    await alice.close();await bob.close()

            finally:
                for p in workers:
                    if p.returncode is None:p.kill()
                await asyncio.gather(*(p.wait() for p in workers))
asyncio.run(main())
