import asyncio
import json

from qkdn_simulator import LinkConfig, NodeConfig, SimulationConfig, SimulationController
from qkdn_simulator.dashboard.server import DashboardServer, snapshot
from qkdn_simulator.key_management.key_models import KMAKey


def config():
    return SimulationConfig((NodeConfig('A'),NodeConfig('B')), (LinkConfig('AB','A','B',secret_key_rate_bps=25600),))


def test_snapshot_aggregates_no_material():
    async def run():
        sim = SimulationController(config())
        await sim.network.nodes['A'].key_manager.kma.key_store.put(KMAKey('secret-id','A','B','AB',0,b'SECRET_MATERIAL'))
        before = await snapshot(sim)
        assert before['status'] == 'ready'
        assert before['nodes'][0]['pool']['stored_keys'] == 1
        assert before['nodes'][0]['pool']['available_keys'] == 0
        assert before['nodes'][0]['pool']['states']['buffered'] == 1
        encoded = json.dumps(before)
        assert 'secret-id' not in encoded and 'SECRET_MATERIAL' not in encoded and 'key_material' not in encoded
        await sim.run(.04)
        after = await snapshot(sim)
        assert after['status'] == 'stopped'
        assert after['links'][0]['source'] == 'A'
        assert after['links'][0]['delivered_blocks'] > 0
        assert after['nodes'][0]['elements']['KSA'] == 'deferred'
        assert after['nodes'][0]['modules'][0]['queue_capacity'] == 8
    asyncio.run(run())


def test_http_routes_bounds_and_shutdown():
    async def run():
        sim=SimulationController(config())
        server=DashboardServer(sim,0)
        await server.start()
        async def request(path, method='GET', host=None, extra=''):
            reader,writer=await asyncio.open_connection('127.0.0.1',server.port)
            writer.write(f'{method} {path} HTTP/1.1\r\nHost: {host or "127.0.0.1:"+str(server.port)}\r\n{extra}\r\n'.encode())
            await writer.drain()
            response=await asyncio.wait_for(reader.read(),2)
            writer.close();await writer.wait_closed()
            return response
        try:
            html=await request('/')
            assert b'200 OK' in html and b'Network topology' in html
            for path in ('/style.css','/app.js'):
                assert b'200 OK' in await request(path)
            response=await request('/api/snapshot')
            assert json.loads(response.split(b'\r\n\r\n',1)[1])['status']=='ready'
            assert b'Content-Security-Policy:' in response
            assert b'404 Not Found' in await request('/../../config.py')
            assert b'405 Method Not Allowed' in await request('/api/snapshot','POST')
            assert b'403 Forbidden' in await request('/api/snapshot',host='attacker.example')
            assert b'403 Forbidden' in await request('/api/snapshot',extra='Origin: https://attacker.example\r\n')
            await sim.start()
            await asyncio.sleep(.55)
            response=await request('/api/snapshot')
            data=json.loads(response.split(b'\r\n\r\n',1)[1])
            assert data['status']=='running' and data['nodes'][0]['pool']['stored_keys']>0
            slow_reader,slow_writer=await asyncio.open_connection('127.0.0.1',server.port)
            await server.close()
            assert await asyncio.wait_for(slow_reader.read(),1)==b''
            slow_writer.close();await slow_writer.wait_closed()
            assert not server._clients and server._sample_task.done()
        finally:
            await server.close()
            await sim.stop()
    asyncio.run(run())


def test_seven_node_key_delivery_dashboard():
    import os
    from pathlib import Path
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[1]
    code = '''
import asyncio, json, tempfile
from pathlib import Path
from qkdn_simulator import SimulationController
from qkdn_simulator.dashboard.__main__ import demo_config, run_session, DEMO_POSITIONS
from qkdn_simulator.dashboard.workload import DeliveryWorkload
from qkdn_simulator.dashboard.server import snapshot
from qkdn_simulator.gateway.certificates import generate
from qkdn_simulator.communication.protocols.key_runtime import KeyDeliveryRuntime
async def main():
    with tempfile.TemporaryDirectory() as tmp:
        config = demo_config()
        pki = Path(tmp)/'pki'
        generate(pki, [prefix+n.node_id for prefix in ('node:','sae:') for n in config.nodes])
        runtime = KeyDeliveryRuntime(pki, {'sae:'+n.node_id:n.node_id for n in config.nodes})
        sim = SimulationController(config, runtime)
        sim.dashboard_positions = DEMO_POSITIONS
        sim.delivery_workload = DeliveryWorkload(sim, interval=1)
        session = asyncio.create_task(run_session(sim, 14))
        async def direct_ready():
            while not all(row['matched_pairs']>0 for name,row in sim.delivery_workload.rows.items()
                          if name!='Alice–Bob relay'):
                await asyncio.sleep(.1)
        await asyncio.wait_for(direct_ready(),10)
        work = sim.delivery_workload
        assert work.rows['Alice–Bob relay']['paused']
        assert work.rows['Alice–Bob relay']['attempts']==0
        assert all(r.completed==0 and not r.sessions for r in (s.relay for s in runtime.supplies.values()))
        work.control('*', paused=True)
        # Editing a rate after pause must never resume a row.
        work.control('Q01', rate=2)
        assert all(row['paused'] for row in work.rows.values())
        async def drained():
            while any(row['in_flight'] for row in work.rows.values()):
                await asyncio.sleep(.02)
        await asyncio.wait_for(drained(), 3)
        before = runtime.summary()['sae_requests']
        await asyncio.sleep(1.5)
        assert runtime.summary()['sae_requests'] == before
        assert all(row['status']=='paused' for row in work.rows.values())
        # Isolate the relay requester: this check must not assume it wins
        # reservations against a synchronized burst of all direct workloads.
        work.control('Alice–Bob relay', paused=False)
        await asyncio.wait_for(asyncio.shield(session), 15)
        data = await snapshot(sim)
        assert len(data['nodes'])==7 and len(data['links'])==8
        assert data['transport']['etsi014_services']==7
        assert all(n['position']==DEMO_POSITIONS[n['id']] for n in data['nodes'])
        assert {frozenset((l['source'],l['target'])) for l in data['links']} == {
            frozenset(pair) for pair in [('Alice','Relay-1'),('Relay-1','Relay-2'),
            ('Relay-2','Bob'),('Alice','Relay-3'),('Relay-3','Bob'),
            ('Alice','Relay-4'),('Relay-4','Relay-5'),('Relay-5','Bob')]}
        assert all(len(n['link_pools'])==(3 if n['id'] in ('Alice','Bob') else 2) for n in data['nodes'])
        assert all(r['matched_pairs']>0 for r in data['delivery_workload']['links']), data['delivery_workload']
        assert all(r['failures']==0 for r in data['delivery_workload']['links']), data['delivery_workload']
        assert data['transport']['relay']['Alice']['completed_keys']>0
        assert data['transport']['relay']['Alice']['last']['route'][0]=='Alice'
        assert data['transport']['relay']['Alice']['last']['route'][-1]=='Bob'
        assert sum(sum(r['consumed_local_blocks'].values()) for r in data['transport']['relay'].values())>0
        assert sum(n['delivery']['delivered'] for n in data['nodes'])>0
        assert 'key_material' not in json.dumps(data) and 'key_ID' not in json.dumps(data)
        assert runtime.proxy.process.returncode is not None
        assert data['status']=='stopped' and data['delivery_workload']['status']=='stopped'
asyncio.run(main())
'''
    result = subprocess.run([sys.executable,'-c',code],cwd=root,
        env=dict(os.environ,OPENSSL_CONF=str(root/'qkdn_simulator/gateway/openssl.cnf')),
        capture_output=True,text=True,timeout=30)
    assert result.returncode==0, result.stdout+'\n'+result.stderr


def test_workload_rate_pause_and_socket_control():
    from qkdn_simulator.dashboard.workload import DeliveryWorkload
    import base64
    import os
    import time
    async def run():
        workload=object.__new__(DeliveryWorkload)
        workload.rows={'AB':{'rate':10.,'paused':False,'status':'ready','attempts':0}}
        workload.changed={'AB':asyncio.Event()}
        calls=[]
        async def attempt(row):
            calls.append(time.monotonic())
        workload.attempt=attempt
        task=asyncio.create_task(workload.worker('AB',workload.rows['AB']))
        await asyncio.sleep(.26)
        assert 2<=len(calls)<=4
        workload.control('AB',10,True)
        await asyncio.sleep(.02)
        before=len(calls)
        await asyncio.sleep(.15)
        assert len(calls)==before
        workload.control('AB',20,False)
        await asyncio.sleep(.13)
        assert len(calls)>=before+2
        task.cancel();await asyncio.gather(task,return_exceptions=True)
        workload.summary=lambda:{'status':'running','links':[]}
        sim=SimulationController(config());sim.delivery_workload=workload
        server=DashboardServer(sim,0)
        await sim.start();await server.start()
        try:
            reader,writer=await asyncio.open_connection('127.0.0.1',server.port)
            host=f'127.0.0.1:{server.port}'
            key=base64.b64encode(os.urandom(16)).decode()
            writer.write((f'GET /ui/workload-socket HTTP/1.1\r\nHost: {host}\r\nOrigin: http://{host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n').encode())
            await writer.drain()
            assert b'101 Switching' in await reader.readuntil(b'\r\n\r\n')
            async def command(data):
                body=json.dumps(data).encode();mask=os.urandom(4)
                assert len(body)<126
                writer.write(bytes([129,128|len(body)])+mask+bytes(b^mask[i%4] for i,b in enumerate(body)))
                await writer.drain()
                header=await reader.readexactly(2)
                return json.loads(await reader.readexactly(header[1]))
            assert (await command({'name':'AB','rate':2,'paused':True}))['ok']
            assert workload.rows['AB']['rate']==2 and workload.rows['AB']['paused']
            assert (await command({'name':'*','paused':True}))['ok']
            assert (await command({'name':'AB','rate':3}))['ok']
            assert workload.rows['AB']['paused']
            from types import SimpleNamespace
            workload.sim = SimpleNamespace(transport=SimpleNamespace(supplies={
                name:SimpleNamespace(store=node.key_manager.kma.key_store)
                for name,node in sim.network.nodes.items()}))
            assert (await command({'action':'limit_link','node':'A','link':'AB','limit':0}))['ok']
            for node in sim.network.nodes.values():
                pool=node.key_manager.kma.key_store.pools['AB']
                assert pool.key_limit==0 and (await pool.summary())['stored_bits']==0
            assert (await command({'action':'limit_link','node':'A','link':'AB','limit':None}))['ok']
            assert not (await command({'name':'AB','rate':-1,'paused':False}))['ok']
            writer.close();await writer.wait_closed()
        finally:
            await server.close();await sim.stop()
    asyncio.run(run())
