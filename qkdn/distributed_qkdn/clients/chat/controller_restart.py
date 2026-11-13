"""Manager restart during bounded chat traffic; never retry failed messages."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import threading
import time
import uuid

from .client import ChatParty, KeyDeliveryError


class ControllerRestartError(ValueError):
    pass


def manager_status(output):
    reports = [json.loads(line) for line in output.splitlines() if line.strip()]
    return {r['target']: r['result'] for r in reports}


def check_controller_restart(bundle, timeout=180):
    root = Path(bundle).resolve()
    configs = [json.loads((root/name/'chat.json').read_text()) for name in ('alice', 'bob')]
    compose = Path(configs[0]['compose']).resolve()
    if Path(configs[1]['compose']).resolve() != compose:
        raise ControllerRestartError('chat parties must use the same deployment')
    topology = json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    if (configs[0]['sae_service'] != 'sae-sae-a' or configs[1]['sae_service'] != 'sae-sae-c'
            or {n['id'] for n in topology['nodes']} != {'A','B','C'}
            or {frozenset((l['tx'],l['rx'])) for l in topology['links']} !=
               {frozenset(('A','B')),frozenset(('B','C'))}):
        raise ControllerRestartError('controller restart check requires the supplied A-B-C chat deployment')
    controller = topology['controller']['id']
    command = ['docker','compose','-f',str(compose)]
    def docker(*args):
        try:
            result = subprocess.run(command+list(args),capture_output=True,text=True,timeout=90)
        except (OSError,subprocess.SubprocessError):
            raise ControllerRestartError('controller restart Docker command failed or timed out') from None
        if result.returncode: raise ControllerRestartError('controller restart Docker command rejected')
        return result.stdout
    def status(): return manager_status(docker('exec','-T','manager','bash','/bundle/admin.sh','status'))
    def ready():
        deadline = time.monotonic()+timeout
        while True:
            try:
                for node in ('node-a','node-b','node-c'):
                    docker('exec','-T',node,'bash','/bundle/check.sh','--network')
                return
            except ValueError:
                if time.monotonic()>=deadline: raise ControllerRestartError('controller network recovery deadline exceeded') from None
                time.sleep(2)
    def restore():
        docker('start','manager')
        docker('up','-d','--no-deps','--force-recreate','dashboard')
    ready()
    before = status()
    desired = before[controller]['desired_links']
    if (not topology.get('generation',{}).get('enabled',True)
            or any(r['mode']!='running' or r['pending'] or r['blocked'] for r in desired.values())):
        raise ControllerRestartError('test requires running established links and enabled generation')
    received = [set(),set()]
    expected = [set(),set()]
    invalid = []
    lock = threading.Lock()
    def notify(index,text):
        with lock:
            if text not in expected[index] or text in received[index]: invalid.append(True)
            received[index].add(text)
    parties = [ChatParty(root/name,lambda text,i=i:notify(i,text)) for i,name in enumerate(('alice','bob'))]
    in_flight = threading.Event()
    class ObservedKeys:
        def __init__(self, provider): self.provider=provider
        def request(self,operation,ident=None):
            if operation=='get': in_flight.set()
            return self.provider.request(operation,ident)
        def start(self): return getattr(self.provider,'start',lambda:None)()
        def close(self): return getattr(self.provider,'close',lambda:None)()
    def payload(sender,label):
        text = label+':'+uuid.uuid4().hex
        with lock: expected[1-sender].add(text)
        return text
    restore_needed=False
    try:
        for party in parties: party.start()
        parties[0].send(payload(0,'baseline'))
        for party in parties: party.keys=ObservedKeys(party.keys)
        def send(index):
            sender=index%2
            text=payload(sender,'active')
            try:
                parties[sender].send(text)
                return sender,text,True
            except (KeyDeliveryError,OSError,RuntimeError,ValueError):
                return sender,text,False
        with ThreadPoolExecutor(max_workers=2) as executor:
            pending=[executor.submit(send,index) for index in range(8)]
            if not in_flight.wait(10): raise ControllerRestartError('chat allocation did not start')
            restore_needed=True
            docker('stop','manager')
            results=[future.result(timeout=90) for future in pending]
        acknowledged=sum(ok for _,_,ok in results)
        with lock:
            if invalid or any(ok and text not in received[1-sender] for sender,text,ok in results):
                raise ControllerRestartError('unexpected duplicate or unreceived acknowledged chat')
            observed=sum(text in received[1-sender] for sender,text,_ in results)
        print(f'PASS: active traffic across manager stop: {acknowledged}/8 acknowledged, {observed}/8 observed; failed requests not retried',flush=True)
        offline=payload(0,'offline-probe')
        try: parties[0].send(offline)
        except KeyDeliveryError: pass
        else: raise ControllerRestartError('new relay allocation unexpectedly succeeded while manager offline')
        with lock:
            if offline in received[1]: raise ControllerRestartError('offline probe reached the peer')
        print('PASS: manager offline rejects new relay-key allocation without delivering the probe',flush=True)
        restore()
        restore_needed=False
        ready()
        after=status()
        if before[controller]['boot']==after[controller]['boot']:
            raise ControllerRestartError('manager boot did not change')
        if any(before[n]['boot']!=after[n]['boot'] for n in 'ABC'):
            raise ControllerRestartError('a node restarted during manager-only restart')
        if after[controller]['desired_links'] != desired:
            raise ControllerRestartError('manager did not restore durable link policies')
        for sender in (0,1): parties[sender].send(payload(sender,'fresh-after-restart'))
        initial={k:v['completed'] for k,v in after[controller]['generation']['links'].items()}
        deadline=time.monotonic()+timeout
        while True:
            generation=status()[controller]['generation']['links']
            if all(generation[k]['completed']>v or generation[k]['state'] in ('target_reached','pool_full')
                   for k,v in initial.items()): break
            if time.monotonic()>=deadline: raise ControllerRestartError('generation did not resume or reach pool policy limits')
            time.sleep(2)
        with lock:
            if invalid: raise ControllerRestartError('unexpected or duplicate chat after manager restart')
        print('PASS: manager boot changed; nodes retained boot identities; link policies restored; generation resumed or obeyed pool limits',flush=True)
        print('PASS: fresh bidirectional chat after manager recovery. No failed message retried; no keys printed.',flush=True)
    finally:
        try:
            if restore_needed: restore()
        finally:
            for party in reversed(parties): party.close()
