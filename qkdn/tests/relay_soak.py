"""Short real-time expiry/idle-connection soak; no secret output."""
import asyncio
import json
import tempfile
from pathlib import Path
from qkdn_simulator import SimulationController, SimulationConfig, NodeConfig, LinkConfig
from qkdn_simulator.gateway.certificates import generate
from qkdn_simulator.communication.protocols.key_runtime import KeyDeliveryRuntime
from qkdn_simulator.interfaces.etsi014 import request


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        pki=Path(tmp)/'pki'
        generate(pki,['node:A','node:B','node:C','sa','sc'])
        runtime=KeyDeliveryRuntime(pki,{'sa':'A','sc':'C'},key_ttl=8)
        config=SimulationConfig(tuple(NodeConfig(n) for n in 'ABC'),
            (LinkConfig('AB','A','B',secret_key_rate_bps=8192),
             LinkConfig('BC','B','C',secret_key_rate_bps=8192)))
        sim=SimulationController(config,runtime)
        successes=0
        async with sim:
            identities={n:runtime._identity(s,['node:'+n]) for n,s in [('A','sa'),('C','sc')]}
            await asyncio.sleep(.75)
            for index in range(16):
                source,target,sa,sb=('A','C','sa','sc') if index%2==0 else ('C','A','sc','sa')
                status,master=await request(identities[source],runtime.proxy.routes['etsi:'+source],
                    'POST','/api/v1/keys/'+sb+'/enc_keys',{'number':1,'size':256})
                assert status==200, (index,status,master.get('message'))
                status,slave=await request(identities[target],runtime.proxy.routes['etsi:'+target],
                    'POST','/api/v1/keys/'+sa+'/dec_keys',{'key_IDs':[{'key_ID':k['key_ID']} for k in master['keys']]})
                assert status==200 and slave==master
                successes+=1
                # Exceeds RPC idle timeout, then traverses multiple short TTL cycles.
                await asyncio.sleep(10 if index==0 else .5)
            assert all(row['errors']==0 for row in runtime.sync_status.values())
            expired=0
            for s in runtime.supplies.values():
                expired+=(await s.store.summary())['states']['expired']
            assert expired>0
        print(json.dumps({'matching_deliveries':successes,'expired_records':expired,'shutdown':'clean'}))


if __name__=='__main__':asyncio.run(main())
