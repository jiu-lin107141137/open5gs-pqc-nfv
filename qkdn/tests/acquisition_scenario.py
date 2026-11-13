"""Real proxy/TLS check: stalled acquisition must not block another local link."""
import asyncio
import tempfile
from pathlib import Path
from qkdn_simulator import SimulationController, SimulationConfig, NodeConfig, LinkConfig
from qkdn_simulator.gateway.certificates import generate
from qkdn_simulator.communication.protocols.proxy_runtime import SharedProxyRuntime


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        pki=Path(tmp)/'pki'
        generate(pki,['node:A','node:B','node:C'])
        runtime=SharedProxyRuntime(pki)
        sim=SimulationController(SimulationConfig(tuple(NodeConfig(n) for n in 'ABC'),
            (LinkConfig('AB','A','B'),LinkConfig('BC','B','C'))),runtime)
        entered,release=asyncio.Event(),asyncio.Event()
        original=runtime._handle
        async def handle(principal,request):
            if request['rp']=='Kq-1':
                if request['payload']['link']=='AB':
                    entered.set()
                    await release.wait()
                return {'admission':'test-completed'}
            return await original(principal,request)
        runtime._handle=handle
        blocked=None
        try:
            await runtime.start(sim.network)
            modules=sim.network.nodes['B'].modules
            slow=runtime.acquisition_client(modules['AB'])
            fast=runtime.acquisition_client(modules['BC'])
            assert slow is runtime.acquisition_client(modules['AB'])
            assert slow is not fast and slow is not runtime.client_for('B','B')
            blocked=asyncio.create_task(slow.request('node:B','Kq-1','acquire',{'link':'AB'}))
            await asyncio.wait_for(entered.wait(),3)
            result=await asyncio.wait_for(fast.request('node:B','Kq-1','acquire',{'link':'BC'}),3)
            assert result['admission']=='test-completed' and not blocked.done()
            await runtime.client_for('B','B').request('node:B','Kq-2','status',{})
            assert not blocked.done()
            release.set()
            await blocked
        finally:
            release.set()
            if blocked is not None:
                await asyncio.gather(blocked,return_exceptions=True)
            await runtime.close()
        assert all(c.stopping for c in runtime.clients.values())
        print('Independent acquisitions, responsive control, clean shutdown')


if __name__=='__main__':asyncio.run(main())
