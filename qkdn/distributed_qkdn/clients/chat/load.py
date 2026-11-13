"""Bounded chat workload. Record metadata only; never retry failed messages."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import threading
import time
import uuid

from .client import ChatParty, KeyDeliveryError


def latency(values):
    if not values:
        return {'count': 0, 'min_ms': None, 'mean_ms': None, 'p50_ms': None, 'p95_ms': None, 'max_ms': None}
    values = sorted(values)
    return {'count': len(values), 'min_ms': round(values[0]*1000, 2),
            'mean_ms': round(sum(values)/len(values)*1000, 2),
            'p50_ms': round(values[math.ceil(len(values)*.5)-1]*1000, 2),
            'p95_ms': round(values[math.ceil(len(values)*.95)-1]*1000, 2),
            'max_ms': round(values[-1]*1000, 2)}


class CountedKeys:
    def __init__(self, provider, profile=lambda name, seconds: None):
        self.provider, self.lock, self.counts = provider, threading.Lock(), {}
        self.profile = profile

    def request(self, operation, ident=None):
        with self.lock:
            counts = self.counts.setdefault(operation, {'attempts': 0, 'confirmed': 0, 'failed_or_uncertain': 0})
            counts['attempts'] += 1
        started = time.perf_counter()
        try:
            result = self.provider.request(operation, ident)
        except Exception:
            with self.lock: counts['failed_or_uncertain'] += 1
            raise
        finally:
            self.profile('etsi_'+operation+'_total', time.perf_counter()-started)
        with self.lock: counts['confirmed'] += 1
        return result

    def snapshot(self):
        with self.lock:
            return {op: dict(values) for op, values in self.counts.items()}

    def start(self):
        return getattr(self.provider, 'start', lambda: None)()

    def close(self):
        return getattr(self.provider, 'close', lambda: None)()


def run_load(bundle, messages=20, concurrency=1, message_bytes=128, interval=0, output=None,
             sample_resources=False, resource_interval=10):
    if (type(messages) is not int or not 1 <= messages <= 1000
            or type(concurrency) is not int or not 1 <= concurrency <= 8
            or type(message_bytes) is not int or not 64 <= message_bytes <= 4096
            or not math.isfinite(interval) or not 0 <= interval <= 60
            or (sample_resources and (not math.isfinite(resource_interval) or not 5 <= resource_interval <= 300))):
        raise ValueError('invalid workload limits')
    stream = None
    if output:
        stream = os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w')
    parties = []
    resources = None
    lock = threading.Lock()
    stop = threading.Event()
    expected = [set(), set()]
    received = [set(), set()]
    unexpected = 0
    duplicate = 0
    timings, successful = [], []
    failures = {'key_service': 0, 'transport_or_protocol': 0}
    reasons = {}
    acknowledged = 0
    finished = 0
    profile_lock = threading.Lock()
    profiles = {}
    def profile(name, seconds):
        with profile_lock:
            profiles.setdefault(name, []).append(seconds)
    def notify(index, text):
        nonlocal unexpected, duplicate
        with lock:
            if text not in expected[index]: unexpected += 1
            elif text in received[index]: duplicate += 1
            else: received[index].add(text)
    try:
        for index, name in enumerate(('alice', 'bob')):
            party = ChatParty(Path(bundle)/name, lambda text, i=index: notify(i, text))
            parties.append(party)
            party.profile = profile
            party.keys.profile = profile
            party.keys = CountedKeys(party.keys, profile)
        for party in parties: party.start()
        if sample_resources:
            from .resources import Resources
            resources = Resources(parties[0].config['compose'], resource_interval)
            resources.start()
        started = time.monotonic()
        def send(index):
            nonlocal acknowledged, finished
            if stop.is_set():
                return
            sender = index % 2
            prefix = 'load:'+uuid.uuid4().hex+':'
            text = prefix+'x'*(message_bytes-len(prefix))
            with lock: expected[1-sender].add(text)
            before = time.monotonic()
            failure = None
            reason = None
            try:
                parties[sender].send(text)
            except KeyDeliveryError as error:
                failure = 'key_service'
                reason = error.code
            except (OSError, RuntimeError, ValueError):
                failure = 'transport_or_protocol'
            elapsed = time.monotonic()-before
            with lock:
                timings.append(elapsed)
                if failure:
                    failures[failure] += 1
                    if reason: reasons[reason] = reasons.get(reason, 0)+1
                else:
                    acknowledged += 1
                    successful.append(elapsed)
                finished += 1
                if finished % max(1, messages//10) == 0 or finished == messages:
                    print(f'Progress: {finished}/{messages} attempts completed; {acknowledged} acknowledged', flush=True)
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            pending = []
            try:
                for index in range(messages):
                    if index and interval: time.sleep(interval)
                    pending.append(executor.submit(send, index))
                for future in pending: future.result()
            except BaseException:
                stop.set()
                for future in pending: future.cancel()
                raise
        duration = time.monotonic()-started
        counts = [p.keys.snapshot() for p in parties]
        allocated = sum(c.get('get', {}).get('confirmed', 0) for c in counts)
        deliveries = sum(len(values) for values in received)
        with profile_lock:
            phase_summary = {name: latency(values) for name, values in sorted(profiles.items())}
        result = {
            'workload': {'messages': messages, 'concurrency': concurrency, 'message_bytes': message_bytes,
                         'sae_mode': os.environ.get('QKDN_SAE_MODE', 'one-shot'),
                         'submission_interval_seconds': interval, 'direction': 'alternating'},
            'attempted': len(timings), 'acknowledged': acknowledged, 'received_unique': deliveries,
            'failed_or_uncertain': sum(failures.values()), 'failures': failures,
            'key_service_failure_reasons': dict(reasons),
            'duplicate_receipts': duplicate, 'unexpected_receipts': unexpected,
            'duration_seconds': round(duration, 3),
            'received_messages_per_second': round(deliveries/max(duration, .001), 3),
            'latency_all_attempts': latency(timings), 'latency_acknowledged': latency(successful),
            'key_delivery_latency': {
                'allocation': phase_summary.get('sae_get_key_delivery', latency([])),
                'retrieval': phase_summary.get('sae_retrieve_key_delivery', latency([])),
                'definition': 'Complete key response received minus HTTP key request send start; successful key responses only.',
                'excludes': ['Docker startup', 'identity setup', 'TCP/TLS establishment', 'JSON decoding'],
            },
            'etsi_requests': {'alice': counts[0], 'bob': counts[1]},
            'confirmed_application_keys': allocated, 'confirmed_application_key_bits': allocated*256,
            'phase_latency': phase_summary,
            'notes': [('No automatic retries. Persistent worker startup precedes the workload and is measured separately.'
                       if os.environ.get('QKDN_SAE_MODE') == 'persistent' else
                       'No automatic retries. Latency includes Docker SAE client startup and key delivery.'),
                      'Confirmed allocations are not total physical pool consumption; uncertain requests may consume more.',
                      'Phases overlap: peer delivery includes receiver retrieval; Docker command includes in-container HTTPS.',
                      ('Worker residual includes private IPC and serialization, not container startup.'
                       if os.environ.get('QKDN_SAE_MODE') == 'persistent' else
                       'Docker residual includes startup, preflight, imports and CLI overhead; it is not pure startup time.'),
                      'Phase sample counts vary on failures or older SAE bundles without timing metadata.',
                      'Received messages and acknowledgments can differ if a reply is lost.'],
        }
        if resources:
            result['resources'] = resources.finish()
        if stream:
            json.dump(result, stream, indent=2)
            stream.write('\n')
        return result
    finally:
        # Close sockets/workers before releasing the report file.
        try:
            if resources: resources.close()
            for party in reversed(parties): party.close()
        finally:
            if stream: stream.close()
