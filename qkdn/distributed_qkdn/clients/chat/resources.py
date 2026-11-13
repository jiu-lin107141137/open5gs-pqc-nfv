"""Optional read-only Docker project sampling; never inspect keys or processes' args."""
import json
import math
from pathlib import Path
import re
import subprocess
import threading
import time


def memory_bytes(value):
    match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)\s*(B|kB|KB|MB|GB|TB|KiB|MiB|GiB|TiB)', value.strip())
    if not match: raise ValueError('invalid memory statistic')
    scales = {'B': 1, 'kB': 1000, 'KB': 1000, 'MB': 1000**2, 'GB': 1000**3, 'TB': 1000**4,
              'KiB': 1024, 'MiB': 1024**2, 'GiB': 1024**3, 'TiB': 1024**4}
    return round(float(match[1])*scales[match[2]])


class Resources:
    def __init__(self, compose, interval=10):
        if not math.isfinite(interval) or not 5 <= interval <= 300:
            raise ValueError('resource interval must be 5–300 seconds')
        self.project = json.loads(Path(compose).read_text())['name']
        self.interval = interval
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, name='resource-sampler')
        self.started = time.monotonic()
        self.samples, self.failures, self.dropped = [], 0, 0

    def command(self, *args):
        response = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=15)
        if response.returncode: raise ValueError('Docker resource inspection failed')
        return response.stdout

    def sample(self):
        try:
            ids = self.command('ps', '-q', '--filter', 'label=com.docker.compose.project='+self.project).split()
            if not 1 <= len(ids) <= 32 or any(not re.fullmatch(r'[0-9a-f]{12,64}', i) for i in ids):
                raise ValueError('invalid selected project container list')
            raw = self.command('stats', '--no-stream', '--format', '{{json .}}', *ids)
            rows = []
            for line in raw.splitlines():
                item = json.loads(line)
                ident = item.get('ID', item.get('Container'))
                if (not isinstance(ident, str) or not re.fullmatch(r'[0-9a-f]{12,64}', ident)
                        or not any(i.startswith(ident) or ident.startswith(i) for i in ids)):
                    raise ValueError('unexpected statistics container')
                if not isinstance(item['Name'], str) or len(item['Name']) > 128:
                    raise ValueError('invalid container name')
                cpu = float(item['CPUPerc'].removesuffix('%'))
                pids = int(item['PIDs'])
                if not math.isfinite(cpu) or cpu < 0 or pids < 0:
                    raise ValueError('invalid numeric statistic')
                rows.append({'container_id': ident, 'name': item['Name'], 'cpu_percent': cpu,
                    'memory_bytes': memory_bytes(item['MemUsage'].split('/')[0]), 'pids': pids})
            if not rows: raise ValueError('empty statistics')
            sample = {'elapsed_seconds': round(time.monotonic()-self.started, 3), 'containers': rows}
            if len(self.samples) < 2048: self.samples.append(sample)
            else: self.dropped += 1
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
            self.failures += 1

    def start(self):
        self.sample()
        self.thread.start()

    def run(self):
        while not self.stopped.wait(self.interval): self.sample()

    def close(self):
        self.stopped.set()
        if self.thread.ident is not None: self.thread.join(timeout=35)

    def finish(self):
        self.close()
        if self.thread.is_alive():
            raise ValueError('resource sampler did not stop')
        self.sample()
        containers = {}
        for sample in self.samples:
            for row in sample['containers']:
                ident = row['container_id']
                summary = containers.setdefault(ident, {'name': row['name'], 'sample_count': 0,
                    'first_memory_bytes': row['memory_bytes'], 'last_memory_bytes': row['memory_bytes'],
                    'observed_peak_memory_bytes': 0, 'observed_peak_cpu_percent': 0, 'observed_peak_pids': 0})
                summary['sample_count'] += 1
                summary['last_memory_bytes'] = row['memory_bytes']
                summary['memory_change_bytes'] = row['memory_bytes']-summary['first_memory_bytes']
                for field, source in [('observed_peak_memory_bytes', 'memory_bytes'),
                                      ('observed_peak_cpu_percent', 'cpu_percent'), ('observed_peak_pids', 'pids')]:
                    summary[field] = max(summary[field], row[source])
        return {'project': self.project, 'interval_seconds': self.interval,
                'sampling_failures': self.failures, 'samples_dropped': self.dropped,
                'containers': containers, 'samples': self.samples,
                'notes': ['Read-only Docker snapshots; observed peaks can miss between-sample spikes.',
                          'CPU percent can exceed 100% on multicore hosts.',
                          'Memory growth can reflect key-pool growth or caches, not necessarily a leak.',
                          'Sampling adds overhead. Initial/final samples bracket workload; startup is excluded from message timing.']}
