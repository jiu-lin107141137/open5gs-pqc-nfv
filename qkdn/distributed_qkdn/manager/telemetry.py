"""Sequenced public snapshots, bounded history, and controller-local freshness."""
from collections import deque
import copy
import math
import threading
import time

from distributed_qkdn.config.dashboard import settings
from distributed_qkdn.config.quantum import parameters

STATES = ('candidate', 'prepared', 'available', 'reserved', 'consumed', 'uncertain', 'expired')
GRANTS = ('pending', 'ready', 'delivered', 'uncertain', 'expired')


def scalar(value):
    if isinstance(value, str):
        return value[:128]
    if type(value) in (int, float) and math.isfinite(value):
        return value
    if type(value) is bool or value is None:
        return value
    raise ValueError('invalid public metric')


def relay_summary(value):
    if not isinstance(value, dict):
        return None
    result = {}
    if 'counts' in value:
        result['counts'] = {k: scalar(v) for k, v in value['counts'].items() if k in ('prepared', 'forwarding', 'done', 'uncertain')}
        last = value.get('last')
    else:
        last = value
    if isinstance(last, dict) and isinstance(last.get('plan'), dict):
        p = last['plan']
        result['last'] = {'state': scalar(last.get('state')), 'tx': scalar(p.get('tx')),
            'nodes': [scalar(v) for v in p.get('nodes', [])[:8]],
            'links': [scalar(v) for v in p.get('links', [])[:7]],
            'number': len(p.get('outputs', [])), 'master': scalar(p.get('master')), 'slave': scalar(p.get('slave')),
            'blocks_per_link': {link: len(batch) for link, batch in zip(p.get('links', []), p.get('ids', []))}}
    return result


def public_snapshot(value, node, boot, links):
    if not isinstance(value, dict) or value.get('id') != node or value.get('boot') != boot:
        raise ValueError('snapshot identity mismatch')
    result = {'id': node, 'boot': boot, 'proxy_alive': value.get('proxy_alive') is True,
              'links': {}, 'link_control': {}, 'km': {'kma': {}, 'ksa': {}}, 'sae_requests': {}}
    for ident in links:
        raw = value.get('links', {}).get(ident, {})
        result['links'][ident] = {k: scalar(v) for k, v in raw.items() if k in (
            'state', 'reason', 'configuration_version', 'candidate_count', 'output_bits', 'raw_bits',
            'detected_bits', 'sifted_bits', 'estimated_qber', 'sample_bits', 'kma_state',
            'reconciliation_leak_bits', 'corrected_bits', 'entropy_budget_bits')}
        control = value.get('link_control', {}).get(ident)
        if control:
            result['link_control'][ident] = {k: scalar(control.get(k)) for k in ('version', 'mode', 'blocked')}
            result['link_control'][ident]['parameters'] = parameters(control.get('parameters', {}))
            result['link_control'][ident]['pending'] = control.get('pending') is not None
        pools = value.get('km', {}).get('kma', {}).get(ident, {})
        result['km']['kma'][ident] = {state: {k: scalar(counts[k]) for k in ('count', 'bits') if k in counts}
            for state, counts in pools.items() if state in STATES}
    ksa = value.get('km', {}).get('ksa', {})
    result['km']['ksa'] = {'delivery_enabled': ksa.get('delivery_enabled') is True,
        'grants': {k: scalar(v) for k, v in ksa.get('grants', {}).items() if k in GRANTS}}
    requests = value.get('sae_requests', {})
    result['sae_requests'] = {'counts': {op: {k: scalar(v) for k, v in counts.items() if k in ('requests', 'successes', 'keys')}
        for op, counts in requests.get('counts', {}).items() if op in ('status', 'enc_keys', 'dec_keys', 'invalid')},
        'recent': [{k: scalar(v) for k, v in row.items() if k in ('time', 'caller', 'operation', 'status', 'keys')}
                   for row in requests.get('recent', [])[-40:]]}
    result['relay'] = relay_summary(value.get('relay'))
    result['transport'] = {k: scalar(v) for k, v in value.get('transport', {}).items() if k in (
        'peer', 'version', 'group', 'peer_signature', 'local_signature', 'cipher')}
    return result


class Telemetry:
    def __init__(self, config, clock=time.monotonic, wall=time.time):
        self.config, self.clock, self.wall = config, clock, wall
        self.settings = settings(config.get('dashboard', {}))
        self.lock = threading.Lock()
        self.rows = {}
        self.links = {node['id']: [l['id'] for l in config['links'] if node['id'] in (l['tx'], l['rx'])] for node in config['nodes']}

    def receive(self, node, payload):
        if node not in self.links or not isinstance(payload, dict) or set(payload) != {'boot', 'seq', 'snapshot'}:
            raise ValueError('invalid telemetry envelope')
        boot, seq = payload['boot'], payload['seq']
        if not isinstance(boot, str) or len(boot) != 32 or type(seq) is not int or seq < 0:
            raise ValueError('invalid telemetry sequence')
        try:
            snapshot = public_snapshot(payload['snapshot'], node, boot, self.links[node])
        except (AttributeError, TypeError, KeyError, OverflowError):
            raise ValueError('invalid telemetry snapshot') from None
        with self.lock:
            old = self.rows.get(node)
            restarts, gaps = (old['restarts'], old['gaps']) if old else (0, 0)
            previous = deque(old['previous'], maxlen=32) if old else deque(maxlen=32)
            history = deque(old['history'], maxlen=120) if old else deque(maxlen=120)
            if old and boot == old['boot']:
                if seq <= old['seq']:
                    raise ValueError('duplicate or out-of-order telemetry')
                gaps += seq-old['seq']-1
            elif old:
                if boot in previous:
                    raise ValueError('retired telemetry boot')
                previous.append(old['boot'])
                restarts += 1
                history.clear()
            received = self.clock()
            history.append({'time': self.wall(), 'available_bits': sum(p.get('available', {}).get('bits', 0) for p in snapshot['km']['kma'].values()),
                            'links': {ident: p.get('available', {}).get('bits', 0) for ident, p in snapshot['km']['kma'].items()}})
            self.rows[node] = {'boot': boot, 'seq': seq, 'snapshot': snapshot, 'received': received,
                'restarts': restarts, 'gaps': gaps, 'previous': previous, 'history': history}
        return {'accepted': True}

    def snapshot(self, history=True):
        """history=False (RPC status): replace the per-node history with its
        length. 9 nodes x 120 samples alone are ~160 KB and pushed the manager
        status reply past transport.MAX_FRAME (2026-11-27 VM A). The dashboard
        reads the full history over HTTP (dashboard_snapshot)."""
        with self.lock:
            now = self.clock()
            result = {}
            for node in self.links:
                row = self.rows.get(node)
                if row is None:
                    result[node] = {'health': 'unknown', 'age_seconds': None, 'snapshot': None,
                                    **({'history': []} if history else {'history_samples': 0})}
                    continue
                age = max(0, now-row['received'])
                health = 'offline' if age >= self.settings['offline_after_seconds'] else 'stale' if age >= self.settings['stale_after_seconds'] else 'online'
                result[node] = {'health': health, 'age_seconds': age, 'boot': row['boot'], 'seq': row['seq'],
                    'restarts': row['restarts'], 'sequence_gaps': row['gaps'], 'snapshot': copy.deepcopy(row['snapshot']),
                    **({'history': list(row['history'])} if history else {'history_samples': len(row['history'])})}
            return result
