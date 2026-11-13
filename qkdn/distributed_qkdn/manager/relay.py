"""Controller-owned bounded route selection and relay authorization journal."""
from collections import deque
import json
from pathlib import Path
import threading
import time
import uuid

from distributed_qkdn.common.agreement import save
from distributed_qkdn.common.relay import validate
from distributed_qkdn.config.km import delivery_window
from distributed_qkdn.common.key_size import blocks


class RelayController:
    def __init__(self, config, directory, client_factory, link_controls):
        self.config, self.client_factory, self.controls = config, client_factory, link_controls
        self.directory = Path(directory)/config['controller']['id']/'relays'
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.recovered_directory = self.directory/'recovered'
        self.recovered_directory.mkdir(exist_ok=True, mode=0o700)
        self.lock = threading.Lock()
        self.admission_slots = threading.BoundedSemaphore(8)
        self.admission_timeout = 2
        self.last = None
        self.pending_recovery = {}
        for path in sorted(self.directory.glob('*.json'), key=lambda p: p.stat().st_mtime):
            record = json.loads(path.read_text())
            if record['state'] not in ('done', 'uncertain'):
                record['state'] = 'uncertain'
                save(path, record)
            if (record['state'] == 'uncertain' and not record.get('recovery_completed', False)
                    and not (self.recovered_directory/(record['plan']['tx']+'.json')).is_file()):
                self.pending_recovery[record['plan']['tx']] = (path.stat().st_mtime, record['plan'])
            self.last = record

    def status(self):
        return self.last

    def complete_recovery(self, transaction):
        if not self.lock.acquire(blocking=False):
            return False
        try:
            path = self.directory/(transaction+'.json')
            record = json.loads(path.read_text())
            if record['state'] != 'uncertain':
                return False
            # Keep original transaction mtime/order intact for latest-relay status.
            save(self.recovered_directory/(transaction+'.json'), {'transaction': transaction, 'retired': True})
            self.pending_recovery.pop(transaction, None)
            return True
        finally:
            self.lock.release()

    def rpc(self, node, operation, payload):
        client = self.client_factory(node)
        try:
            return client.request(node, 'relay', operation, payload)
        finally:
            client.shutdown()

    def choose(self, source, target, number, size=256, detailed=False):
        graph = {}
        for link in self.config['links']:
            record = self.controls[link['id']].record
            if record['mode'] == 'stopped' or record['pending'] or record['blocked']:
                continue
            for a, b in ((link['tx'], link['rx']), (link['rx'], link['tx'])):
                graph.setdefault(a, []).append((b, link['id']))
        queue = deque([([source], [])])
        cache = {}
        expansions, candidates = 0, 0
        while queue and expansions < 2048 and candidates < 64:
            nodes, links = queue.popleft()
            expansions += 1
            if nodes[-1] == target:
                candidates += 1
                if len(nodes) < 3:
                    continue
                batches, deadlines = [], []
                for edge, link in enumerate(links):
                    if link not in cache:
                        configured = next(l for l in self.config['links'] if l['id'] == link)
                        try:
                            inventories = [self.rpc(n, 'inventory', {'link': link}) for n in (configured['tx'], configured['rx'])]
                            remote = {r['id']: r['expires'] for r in inventories[1]}
                            sizes={r['id']:r.get('bits',256) for r in inventories[1]}
                            cache[link] = [(r['id'], min(r['expires'], remote[r['id']]),r.get('bits',256)) for r in inventories[0] if r['id'] in remote and r.get('bits',256)==sizes[r['id']]]
                        except (OSError, RuntimeError, ValueError):
                            cache[link] = []
                    need = number*size*(2 if edge == 0 else 1)
                    selected=[]
                    total=0
                    for row in cache[link]:
                        if row[1]<=time.time()+delivery_window(self.config.get('km',{}))+1:continue
                        selected.append(row)
                        total+=row[2]
                        if total>=need:break
                    if total<need:
                        break
                    batches.append(selected)
                    deadlines.extend(r[1] for r in selected)
                if len(batches) == len(links):
                    return nodes, links, batches if detailed else [[r[0] for r in batch] for batch in batches], min(deadlines)-1
            elif len(nodes) < 8:
                for peer, link in graph.get(nodes[-1], []):
                    if peer not in nodes and len(queue) < 2048:
                        queue.append((nodes+[peer], links+[link]))
        raise ValueError('no route with sufficient paired resources')

    def request(self, caller, payload):
        if not isinstance(payload, dict) or set(payload) not in ({'master', 'slave', 'number'},{'master','slave','number','size'}):
            raise ValueError('invalid relay demand')
        saes = {s['id']: s for s in self.config.get('saes', [])}
        if not isinstance(payload['master'], str) or not isinstance(payload['slave'], str):
            raise ValueError('invalid SAE IDs')
        a, b = saes.get(payload['master']), saes.get(payload['slave'])
        if not a or not b or caller != a['node'] or b['id'] not in a['peers'] or a['id'] not in b['peers']:
            raise PermissionError('unauthorized relay demand')
        number = payload['number']
        size=payload.get('size',256)
        blocks(size)
        if type(number) is not int or not 1 <= number <= 16:
            raise ValueError('invalid relay batch')
        if not self.admission_slots.acquire(blocking=False):
            return {'error': 'relay_admission_full'}
        if not self.lock.acquire(timeout=self.admission_timeout):
            self.admission_slots.release()
            return {'error': 'relay_admission_timeout'}
        try:
            if sum(1 for _ in self.directory.glob('*.json')) >= 10000:
                return {'error': 'relay_journal_full'}
            try:
                nodes, links, ids, expires = self.choose(caller, b['node'], number, size, True)
            except ValueError:
                return {'error': 'relay_no_paired_route'}
            plan = {'tx': str(uuid.uuid4()), 'nodes': nodes, 'links': links, 'ids': [[r[0] for r in batch] for batch in ids],
                    'outputs': [str(uuid.uuid4()) for _ in range(number)],
                    'master': a['id'], 'slave': b['id'], 'expires': expires}
            if size!=256:plan['size']=size
            plan['input_bits']=[[r[2] for r in batch] for batch in ids]
            validate(plan, self.config.get('saes', []), self.config['links'])
            path = self.directory/(plan['tx']+'.json')
            record = {'plan': plan, 'state': 'preparing'}
            self.last = record
            save(path, record)
            try:
                for node in nodes:
                    self.rpc(node, 'prepare', {'plan': plan})
                record = {'plan': plan, 'state': 'forwarding'}
                self.last = record
                save(path, record)
                result = self.rpc(nodes[0], 'execute', {'tx': plan['tx']})
                if result.get('outputs') != plan['outputs']:
                    raise ValueError('unexpected relay result')
                self.last = {'plan': plan, 'state': 'done'}
                save(path, self.last)
                return {'outputs': plan['outputs']}
            except (OSError, RuntimeError, ValueError):
                self.last = {'plan': plan, 'state': 'uncertain'}
                save(path, self.last)
                self.pending_recovery[plan['tx']] = (path.stat().st_mtime, plan)
                for node in nodes:
                    try:
                        self.rpc(node, 'quarantine', {'tx': plan['tx']})
                    except (OSError, RuntimeError, ValueError):
                        pass
                return {'error': 'relay_outcome_uncertain'}
        finally:
            self.lock.release()
            self.admission_slots.release()
