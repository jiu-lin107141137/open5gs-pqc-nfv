"""One synchronous controller worker per link; no shared simulation event loop."""
import threading


class GenerationWorker:
    def __init__(self, ident, service, settings):
        self.ident, self.service, self.settings = ident, service, settings
        self.lock = threading.Lock()
        self.full = False
        self.metrics = {'state': 'starting', 'attempts': 0, 'completed': 0, 'failed': 0, 'generated_bits': 0}
        self.thread = threading.Thread(target=self.run, name='generation:'+ident)

    def status(self):
        with self.lock:
            return dict(self.metrics)

    def report(self, **values):
        with self.lock:
            self.metrics.update(values)

    def step(self):
        manager, ident, cfg = self.service, self.ident, self.settings
        if manager.command_pending[ident].is_set():
            self.report(state='command_pending')
            return cfg['poll_seconds']
        if not manager.controller_round_locks[ident].acquire(blocking=False):
            self.report(state='busy')
            return cfg['poll_seconds']
        try:
            if manager.command_pending[ident].is_set() or manager.stopped.is_set():
                return cfg['poll_seconds']
            control = manager.controller_controls[ident]
            record = control.record
            if record['pending'] or record['blocked']:
                self.report(state='agreement_pending')
                return cfg['poll_seconds']
            if record['mode'] != 'running':
                self.report(state=record['mode'])
                return cfg['poll_seconds']
            pools = []
            for node in (control.link['tx'], control.link['rx']):
                client = manager.make_client(node)
                try:
                    pools.append(client.request(node, 'deployment', 'pool_status',
                                                {'link': ident, 'horizon_seconds': cfg['refresh_horizon_seconds']}))
                finally:
                    client.shutdown()
            output = record['parameters']['output_bits']
            # Stock = material that stays deliverable beyond the refresh horizon.
            available = [pool.get('deliverable_bits', pool['available_bits']) for pool in pools]
            # Target hysteresis requires room at both endpoints. Asymmetric pools
            # cannot be repaired by overfilling the fuller endpoint.
            if self.full and max(available) <= cfg['resume_bits']:
                self.full = False
            if max(available)+output > cfg['target_bits']:
                self.full = True
            self.report(pools=pools)
            if self.full:
                self.report(state='target_reached')
                return cfg['poll_seconds']
            if any(pool['used_bits']+output > pool['capacity_bits'] for pool in pools):
                self.report(state='pool_full')
                return cfg['poll_seconds']
            self.report(state='generating')
            with self.lock:
                self.metrics['attempts'] += 1
            result = manager.run_round_locked(ident)
            success = result['state'] == 'complete' and result.get('kma_state') == 'available'
            with self.lock:
                self.metrics['completed' if success else 'failed'] += 1
                if success:
                    self.metrics['generated_bits'] += result.get('output_bits', 0)
                self.metrics['last_round'] = {k: result[k] for k in ('state', 'configuration_version', 'kma_state', 'reason') if k in result}
            self.report(state='waiting' if success else 'round_failed')
            return cfg['round_interval_seconds'] if success else cfg['retry_seconds']
        finally:
            manager.controller_round_locks[ident].release()

    def run(self):
        while not self.service.stopped.is_set():
            try:
                delay = self.step()
            except (OSError, RuntimeError, ValueError):
                # Do not retain peer exception text or key-bearing data.
                self.report(state='endpoint_unavailable_or_not_ready')
                delay = self.settings['retry_seconds']
            if self.service.stopped.wait(delay):
                break
        self.report(state='shutdown')
