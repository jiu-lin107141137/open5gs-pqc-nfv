"""Conservative metadata-only sweeps. Never resurrect uncertain material."""
import json
import threading
import time


class RecoveryWorker:
    def __init__(self, service):
        self.service = service
        self.cursors = {}
        self.boots = {}
        self.lock = threading.Lock()
        self.metrics = {'sweeps': 0, 'quarantined': 0, 'retired_grants': 0, 'failures': 0,
                        'state': 'waiting', 'last_sweep': None, 'last_success': None,
                        'last_sweep_failures': 0, 'skipped_links': 0}
        self.thread = threading.Thread(target=self.run, name='key-recovery')

    def status(self):
        with self.lock:
            return dict(self.metrics)

    def count(self, **values):
        with self.lock:
            for key, value in values.items():
                self.metrics[key] += value

    def rpc(self, node, operation, payload):
        client = self.service.make_client(node)
        try:
            return client.request(node, 'recovery', operation, payload)
        finally:
            client.shutdown()

    def recent(self, link):
        # Exact terminal uncertainty can be propagated during generation.
        # The node atomically rechecks state and age before quarantining;
        # candidates, prepared and reserved keys are never changed here.
        for local, peer in ((link['tx'], link['rx']), (link['rx'], link['tx'])):
            recent = self.rpc(peer, 'uncertain_recent', {'link': link['id']})['ids']
            if recent:
                states = self.rpc(local, 'states', {'link': link['id'], 'ids': recent})['states']
                bad = [ident for ident in recent if states[ident] == 'available']
                if bad:
                    result = self.rpc(local, 'quarantine', {'link': link['id'], 'ids': bad})
                    self.count(quarantined=result['quarantined'])

    def link(self, link):
        self.recent(link)
        for local, peer in ((link['tx'], link['rx']), (link['rx'], link['tx'])):
            cursor = self.cursors.get((link['id'], local), 0)
            rows = self.rpc(local, 'page', {'link': link['id'], 'after': cursor})['rows']
            ids = [row['id'] for row in rows if row['old']]
            if ids:
                states = self.rpc(peer, 'states', {'link': link['id'], 'ids': ids})['states']
                bad = [ident for ident in ids if states[ident] in ('missing', 'uncertain', 'consumed', 'expired')]
                if bad:
                    result = self.rpc(local, 'quarantine', {'link': link['id'], 'ids': bad})
                    self.count(quarantined=result['quarantined'])
            # Never infer absence from a truncated inventory. Ask exact IDs.
            self.cursors[link['id'], local] = rows[-1]['cursor'] if len(rows) == 128 else 0

    def relays(self):
        controller = self.service.relay
        if not controller.lock.acquire(blocking=False):
            return False
        try:
            # Completed workload journals must not delay uncertain transactions.
            # The controller reconstructs this pending index from durable journals.
            eligible = [item for item in controller.pending_recovery.values() if item[0] <= time.time()-60]
            pending = [plan for _, plan in sorted(eligible, key=lambda item: item[0], reverse=True)[:128]]
        finally:
            controller.lock.release()
        # Uncertain journal records are terminal. Release the allocation lock
        # before network I/O so offline nodes do not block new relay requests.
        for plan in pending:
            acknowledged = True
            for node in plan['nodes']:
                if self.service.stopped.is_set():
                    return False
                try:
                    result = self.rpc(node, 'retire_relay', {'tx': plan['tx']})
                    self.count(retired_grants=result['retired'])
                except (OSError, RuntimeError, ValueError, KeyError):
                    acknowledged = False
                    self.count(failures=1)
            if acknowledged:
                controller.complete_recovery(plan['tx'])
        return True

    def step(self):
        manager = self.service
        reports = getattr(manager, 'report_snapshot', lambda: {})()
        changed = {node for node, report in reports.items()
                   if report.get('boot') and self.boots.get(node) != report['boot']}
        for node in changed:
            self.boots[node] = reports[node]['boot']
        for link in manager.config['links']:
            if changed.intersection((link['tx'], link['rx'])):
                for node in (link['tx'], link['rx']):
                    self.cursors.pop((link['id'], node), None)
        before = self.status()['failures']
        skipped = 0
        with self.lock:
            self.metrics['state'] = 'sweeping'
        for link in manager.config['links']:
            ident = link['id']
            if manager.stopped.is_set():
                return
            if manager.command_pending[ident].is_set():
                skipped += 1
                continue
            if not manager.controller_round_locks[ident].acquire(blocking=False):
                skipped += 1
                # Continuous rounds can occupy this lock at every sweep.
                # Keep the full inventory scan gated, but do not starve
                # exact-ID propagation of a peer's terminal quarantine.
                try:
                    self.recent(link)
                except (OSError, RuntimeError, ValueError, KeyError):
                    self.count(failures=1)
                continue
            try:
                self.link(link)
            except (OSError, RuntimeError, ValueError, KeyError):
                self.count(failures=1)
            finally:
                manager.controller_round_locks[ident].release()
        try:
            relay_checked = self.relays()
        except (OSError, RuntimeError, ValueError, KeyError):
            self.count(failures=1)
            relay_checked = False
        self.direct_deliveries()
        with self.lock:
            failures = self.metrics['failures']-before
            now = time.time()
            state = 'checks_failed' if failures else 'partial' if skipped or not relay_checked else 'healthy'
            self.metrics.update(state=state, last_sweep=now,
                                last_sweep_failures=failures, skipped_links=skipped)
            self.metrics['sweeps'] += 1
            if state == 'healthy':
                self.metrics['last_success'] = now

    def direct_deliveries(self):
        for endpoint in self.service.config.get('nodes', []):
            if self.service.stopped.is_set():
                return
            node = endpoint['id']
            try:
                page = self.rpc(node, 'direct_page', {'after': self.cursors.get(('direct', node), 0)})
                for row in page['rows']:
                    plan = row['plan']
                    if plan['source'] != node:
                        raise ValueError('wrong direct source')
                    state = self.rpc(node, 'direct_state', {'plan': plan})['state']
                    if state != 'uncertain':
                        continue
                    # Never infer an uncertain source from a target-only record.
                    # Both nodes validate the complete journaled plan on mutation.
                    for target in (plan['target'], node):
                        result = self.rpc(target, 'retire_direct', {'plan': plan})
                        self.count(retired_grants=result['retired'])
                self.cursors['direct', node] = page['next']
            except (OSError, RuntimeError, ValueError, KeyError):
                self.count(failures=1)

    def run(self):
        while not self.service.stopped.wait(30):
            self.step()
        with self.lock:
            self.metrics['state'] = 'stopped'
