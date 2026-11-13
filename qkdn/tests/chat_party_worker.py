"""Independent test party; stdout contains only readiness and aggregate results."""
import asyncio
import json
import sys
from qkdn_simulator.chat.client import ChatParty
from qkdn_simulator.communication import framing
from qkdn_simulator.communication.connections import close_writer


async def main():
    received=asyncio.Event()
    def notify(event):
        if event.get('direction')=='received':
            expected='hello from alice' if sys.argv[2]=='bob' else 'hello from bob'
            assert event['plaintext']==expected
            received.set()
    party=ChatParty(sys.argv[1],notify,listen_port=0)
    try:
        await party.start()
        print(json.dumps({'port':party.port}),flush=True)
        command=json.loads(await asyncio.to_thread(sys.stdin.readline))
        party.config['peer_port']=command['peer_port']
        if sys.argv[2]=='alice':
            message=await party.send('hello from alice')
            # Replay the authenticated ciphertext on a new authenticated socket.
            reader,writer=await asyncio.open_connection('127.0.0.1',party.config['peer_port'],
                ssl=party.peer_identity.context,server_hostname='gateway.local')
            try:
                party.peer_identity.verify(writer)
                writer.write(framing.encode(message));await writer.drain()
                assert await asyncio.wait_for(reader.read(),5)==b''
            finally:
                await close_writer(writer)
            await asyncio.wait_for(received.wait(),15)
        else:
            await asyncio.wait_for(received.wait(),15)
            await party.send('hello from bob')
            await asyncio.sleep(1)
        print(json.dumps({'received':1,'sent':1}),flush=True)
    finally:
        await party.close()
asyncio.run(main())
