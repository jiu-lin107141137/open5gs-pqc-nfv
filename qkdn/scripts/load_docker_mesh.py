#!/usr/bin/env python3
"""Concurrent mesh key delivery workload; metadata-only output, no retries."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hmac
import json
import math
import os
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from distributed_qkdn.clients.chat.persistent import PersistentDockerKeys
from distributed_qkdn.clients.chat.client import KeyDeliveryError
from distributed_qkdn.clients.chat.load import latency
from mesh_inventory import Inventory, prefill


def workload(compose, requests, concurrency, interval, factory=PersistentDockerKeys,
             inventory=None, prefill_blocks=128, prefill_timeout=600):
    workers = []
    profiles = {'allocation': [], 'retrieval': []}
    failures = {}
    completed = matched = next_index = 0
    lock = threading.Lock()
    next_send = 0.0
    totals = []
    samples = []
    diagnostics = ThreadPoolExecutor(max_workers=1) if inventory else None
    before = None
    def profile(name, seconds):
        if name in ('sae_get_key_delivery', 'sae_retrieve_key_delivery'):
            with lock:
                profiles['allocation' if name == 'sae_get_key_delivery' else 'retrieval'].append(seconds)
    def lane(pair):
        nonlocal next_index, completed, matched, next_send
        while True:
            with lock:
                if next_index >= requests: return
                next_index += 1
                due = max(time.monotonic(), next_send)
                next_send = due+interval
            delay = due-time.monotonic()
            if delay > 0: time.sleep(delay)
            started = time.perf_counter()
            success = False
            try:
                ident, key = pair[0].request('get')
                _, remote = pair[1].request('retrieve', ident)
                if not hmac.compare_digest(key, remote):
                    raise KeyDeliveryError('endpoint mismatch', 'key_response_invalid_or_unreadable')
                success = True
            except KeyDeliveryError as error:
                with lock:
                    reason = getattr(error, 'code', 'key_delivery_unclassified')
                    failures[reason] = failures.get(reason, 0)+1
                    if diagnostics and len(samples)<3 and (not samples or samples[-1].done()):
                        samples.append(diagnostics.submit(inventory.snapshot))
            finally:
                with lock:
                    completed += 1
                    matched += int(success)
                    totals.append(time.perf_counter()-started)
                    if completed % max(1, requests//10) == 0:
                        print(f'Progress: {completed}/{requests}; {matched} matched', flush=True)
    try:
        for _ in range(concurrency):
            pair = []
            for service, peer in [('sae-sae-a', 'SAE-H'), ('sae-sae-h', 'SAE-A')]:
                worker = factory({'compose': str(compose), 'sae_service': service, 'peer_sae': peer})
                workers.append(worker)
                worker.profile = profile
                worker.start()
                pair.append(worker)
        pairs = [workers[i:i+2] for i in range(0, len(workers), 2)]
        if inventory:
            print(f'Waiting for at least {prefill_blocks} paired eligible blocks on every link...', flush=True)
            filled,before = prefill(inventory,prefill_blocks,prefill_timeout)
            if not filled:
                return {'status':'prefill_timeout','attempted':0,'failed_or_uncertain':0,
                        'prefill_blocks':prefill_blocks,'inventory_before':before}
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(lane, pairs))
        duration = time.perf_counter()-started
        report = {'status':'completed','workload': {'allocation_requests': requests, 'concurrency': concurrency,
                            'submission_interval_seconds': interval},
                'attempted': completed, 'matched_deliveries': matched,
                'failed_or_uncertain': completed-matched, 'failure_reasons': failures,
                'duration_seconds': round(duration, 3),
                'matched_deliveries_per_second': round(matched/duration, 3) if duration else 0,
                'allocation_key_latency': latency(profiles['allocation']),
                'retrieval_key_latency': latency(profiles['retrieval']),
                'delivery_pair_wall_latency': latency(totals),
                'notes': ['Each allocation is followed by one retrieval when allocation succeeds.',
                          'Key latency: request send to complete key response; excludes TCP/TLS setup and Docker startup.',
                          'One independent persistent SAE worker pair per lane; no automatic retries or restarts.',
                          'Zero interval means no intentional pacing; concurrency bounds outstanding delivery pairs.',
                          'No node is stopped; controller may select any eligible route. No keys printed.']}
        if inventory:
            report.update(prefill_blocks=prefill_blocks, inventory_before=before,
                          inventory_after=inventory.snapshot(),
                          failure_inventory_samples=[future.result() for future in samples])
            report['notes'].append('Snapshots are sequential observations, not atomic or proof of failure cause. Up to three failure-time samples add Docker/SQLite overhead; ID intersections are capped at 8192 per endpoint. RPC window is the first 512 eligible IDs; this diagnostic uses the configured minimum remaining lifetime.')
        return report
    finally:
        if diagnostics: diagnostics.shutdown(wait=True)
        for worker in reversed(workers): worker.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose', type=Path, default=Path(__file__).resolve().parents[1]/'dist/qkdn-mesh8/compose.json')
    parser.add_argument('--requests', type=int, default=1000)
    parser.add_argument('--concurrency', type=int, default=4)
    parser.add_argument('--interval', type=float, default=0)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--prefill-blocks',type=int,default=128)
    parser.add_argument('--prefill-timeout',type=float,default=600)
    parser.add_argument('--minimum-lifetime',type=float,default=60)
    args = parser.parse_args()
    if not (1 <= args.requests <= 10000 and 1 <= args.concurrency <= 16
            and math.isfinite(args.interval) and 0 <= args.interval <= 60
            and 2<=args.prefill_blocks<=8192
            and math.isfinite(args.prefill_timeout) and 0<=args.prefill_timeout<=3600
            and math.isfinite(args.minimum_lifetime) and 31<=args.minimum_lifetime<=3600):
        parser.error('requests: 1–10000; concurrency: 1–16; interval: 0–60 seconds')
    try:
        compose = args.compose.resolve()
        if json.loads(compose.read_text())['name'] != 'qkdn-mesh8':
            raise ValueError('requires qkdn-mesh8')
        config=json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
        with os.fdopen(os.open(args.output, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), 'w') as stream:
            report = workload(compose, args.requests, args.concurrency, args.interval,
                inventory=Inventory(compose,config,args.minimum_lifetime),
                prefill_blocks=args.prefill_blocks,prefill_timeout=args.prefill_timeout)
            json.dump(report, stream, indent=2)
            stream.write('\n')
        print(json.dumps(report, indent=2))
        return 0 if report['status']=='completed' and not report['failed_or_uncertain'] else 1
    except (OSError, ValueError, KeyError, KeyDeliveryError):
        print('Mesh load failed; check project health, worker access and unused output path. No automatic retry.', file=sys.stderr)
        return 1


if __name__ == '__main__': sys.exit(main())
