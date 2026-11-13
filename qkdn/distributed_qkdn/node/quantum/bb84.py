"""Independent link endpoints, synchronous RPC, and isolated RX reconstruction.

Successful output is passed to synchronous KMA when attached.
The entropy budget is heuristic and does not constitute a QKD security proof.
"""
import hmac
import json
import math
import random
import select
import subprocess
import sys
import threading
import time

from distributed_qkdn.node.quantum.postprocessing import verification_tag, toeplitz


from distributed_qkdn.config.quantum import DEFAULTS, parameters
from .reconciliation import Reconciler, parity, validate_queries


def budget(n, qber, p, leakage=0):
    q = min(.5, qber + p['estimation_margin'])
    entropy = 0 if q == 0 else -q * math.log2(q) - (1-q) * math.log2(1-q)
    return math.floor(n * (1-entropy)) - leakage - 392 - p['privacy_margin_bits']


class RoundAbort(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


ABORT_REASONS = {'qber', 'verification', 'insufficient_entropy_budget', 'insufficient_sifted_bits',
                 'key_confirmation', 'deadline', 'shutdown', 'peer_abort', 'reconciliation_limit'}


def bits(value, count):
    if not isinstance(value, list) or len(value) != count or any(type(x) is not int or x not in (0, 1) for x in value):
        raise ValueError('invalid bits')
    return value


def confirmation(key, session):
    return hmac.digest(key, ('BB84-confirm:' + session).encode(), 'sha256')[:16].hex()


class QuantumWorker:
    def __init__(self, session, count):
        self.process = subprocess.Popen([sys.executable, '-m', 'distributed_qkdn.node.quantum.worker'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        try:
            self.call({'op': 'reserve', 'session': session, 'count': count})
        except BaseException:
            self.close()
            raise

    def call(self, message):
        self.process.stdin.write(json.dumps(message) + '\n')
        self.process.stdin.flush()
        if not select.select([self.process.stdout], [], [], 2)[0]:
            raise TimeoutError('quantum worker deadline')
        response = json.loads(self.process.stdout.readline())
        if not response['ok']:
            raise ValueError('quantum worker rejected transition')
        return response['result']

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()


class LinkSession:
    def __init__(self, node, link, client_factory, stopped, kma=None):
        self.node, self.link, self.client_factory, self.stopped = node, link, client_factory, stopped
        self.version = 1
        self.kma = kma
        self.p = parameters(link.get('bb84', {}))
        self.lock = threading.RLock()
        self.state = None
        self.seen = set()
        self.candidates = {}  # Private module output; not available for SAE supply.
        self.last = {'state': 'idle'}
        self.rng = random.SystemRandom()

    def snapshot(self):
        with self.lock:
            return {**self.last, 'candidate_count': len(self.candidates)}

    def close(self):
        with self.lock:
            if self.state and self.state.get('worker'):
                self.state['worker'].close()
                self.state.pop('worker')

    def arm(self, session):
        with self.lock:
            if self.state and self.state['stage'] not in ('complete', 'aborted') and time.monotonic() < self.state['deadline']:
                raise ValueError('link busy')
            if not self.kma and (session in self.seen or len(self.seen) >= 10000 or len(self.candidates) >= 128):
                raise ValueError('session replay or module capacity exceeded')
            if self.kma:
                self.kma.begin_round(self.link['id'], session)
            self.close()
            if not self.kma:
                self.seen.add(session)
            self.state = {'session': session, 'stage': 'armed', 'deadline': time.monotonic() + 15}
            self.last = {'state': 'armed', 'session': session, 'configuration_version': self.version}

    def abort(self, reason):
        self.close()
        self.state = {key: self.state[key] for key in ('session', 'deadline')}
        self.state['stage'] = 'aborted'
        self.last.update(state='aborted', reason=reason)
        return {'aborted': reason}

    def expire(self):
        if not self.lock.acquire(blocking=False):
            return
        try:
            if self.state and self.state['stage'] not in ('complete', 'aborted') and time.monotonic() > self.state['deadline']:
                self.abort('deadline')
        finally:
            self.lock.release()

    def handle(self, operation, payload):
        with self.lock:
            if not isinstance(payload, dict) or not self.state or payload.get('session') != self.state['session']:
                raise ValueError('unknown session')
            if payload.get('configuration_version', self.version) != self.version:
                raise ValueError('round configuration version mismatch')
            if time.monotonic() > self.state['deadline']:
                self.abort('deadline')
                raise ValueError('expired round')
            if operation == 'abort':
                if self.state['stage'] == 'complete':
                    raise ValueError('completed round')
                if self.state['stage'] == 'aborted':
                    return {'aborted': self.last['reason']}
                return self.abort('peer_abort')
            if self.node != self.link['rx']:
                raise ValueError('wrong endpoint role')
            s, p = self.state, self.p
            expected = {'reserve': 'armed', 'prepare': 'reserved', 'sift': 'measured',
                        'sample': 'sifted', 'reconcile': 'estimated', 'reconcile-parities': 'reconciling', 'privacy': 'verified', 'commit': 'derived'}
            if operation not in expected or s['stage'] != expected[operation]:
                raise ValueError('invalid round transition')
            fields = {'reserve': set(), 'prepare': {'bits', 'bases'}, 'sift': {'bases'},
                      'sample': {'sample'}, 'reconcile': {'salt', 'tag'},
                      'reconcile-parities': {'batch', 'parities'},
                      'privacy': {'seed'}, 'commit': {'confirmation'}}[operation]
            if not fields <= set(payload) or set(payload) - fields - {'link', 'session', 'configuration_version'}:
                raise ValueError('invalid stage payload')
            if operation == 'reserve':
                s['worker'] = QuantumWorker(s['session'], p['raw_bits'])
                s['stage'] = 'reserved'
                return {'ready': True}
            if operation == 'prepare':
                # Preparation descriptors are forwarded only to trusted reconstruction.
                result = s['worker'].call({'op': 'measure', 'session': s['session'],
                    'bits': payload['bits'], 'bases': payload['bases'], 'channel': p})
                s['worker'].close()
                del s['worker']
                s['outcomes'] = result['outcomes']
                s['stage'] = 'measured'
                self.last.update(state='measured', raw_bits=p['raw_bits'], detected_bits=len(s['outcomes']))
                return {'detections_bases': [[i, basis] for i, basis, _ in s['outcomes']]}
            if operation == 'sift':
                bases = bits(payload['bases'], p['raw_bits'])
                s['bits'] = [bit for i, basis, bit in s.pop('outcomes') if bases[i] == basis]
                s['stage'] = 'sifted'
                self.last['sifted_bits'] = len(s['bits'])
                return {'sifted_bits': len(s['bits'])}
            if operation == 'sample':
                sample = payload['sample']
                count = max(1, int(len(s['bits']) * p['sample_fraction']))
                if not isinstance(sample, list) or len(sample) != count:
                    raise ValueError('invalid sample size')
                positions = []
                errors = 0
                for item in sample:
                    if not isinstance(item, list) or len(item) != 2:
                        raise ValueError('invalid sample')
                    i, bit = item
                    if type(i) is not int or not 0 <= i < len(s['bits']) or type(bit) is not int or bit not in (0, 1):
                        raise ValueError('invalid sample value')
                    positions.append(i)
                    errors += s['bits'][i] != bit
                if len(set(positions)) != count:
                    raise ValueError('duplicate sample index')
                removed = set(positions)
                s['bits'] = [b for i, b in enumerate(s['bits']) if i not in removed]
                n = len(s['bits'])
                s['qber'] = qber = errors / count
                qber = errors / count
                self.last.update(estimated_qber=qber, sample_bits=count)
                if qber > p['qber_threshold']:
                    return {**self.abort('qber'), 'estimated_qber': qber, 'sample_bits': count}
                s['budget'] = budget(n, qber, p)
                if s['budget'] < p['output_bits']:
                    return self.abort('insufficient_entropy_budget')
                s['stage'] = 'estimated'
                return {'errors': errors, 'sample_bits': count, 'budget': s['budget']}
            if operation == 'reconcile':
                if not isinstance(payload['salt'], str) or not isinstance(payload['tag'], str):
                    raise ValueError('invalid verification fields')
                salt = bytes.fromhex(payload['salt'])
                if len(salt) != 16 or len(payload['tag']) != 32:
                    raise ValueError('invalid verification fields')
                s['verification'] = (salt, payload['tag'])
                s['reconciler'] = Reconciler(s['bits'], s['qber'], salt,
                    lambda values: verification_tag(values, salt) == payload['tag'])
                s['leakage'], s['batch'] = 0, 0
                s['stage'] = 'reconciling'
                return self.reconciliation_reply()
            if operation == 'reconcile-parities':
                if type(payload['batch']) is not int or payload['batch'] != s['batch']:
                    raise ValueError('parity batch replay or conflict')
                return self.reconciliation_reply(payload['parities'])
            if operation == 'privacy':
                seed = bits(payload['seed'], len(s['bits']) + p['output_bits'] - 1)
                s['key'] = toeplitz(s.pop('bits'), seed, p['output_bits'])
                s['stage'] = 'derived'
                return {'confirmation': confirmation(s['key'], s['session'])}
            if operation == 'commit':
                if not isinstance(payload['confirmation'], str) or not hmac.compare_digest(payload['confirmation'], confirmation(s['key'], s['session'])):
                    return self.abort('key_confirmation')
                self.finish(s.pop('key'))
                return {'confirmed': True, 'key_id': s['session']}

    def reconciliation_reply(self, answers=None):
        s, p = self.state, self.p
        groups = s['reconciler'].next(answers)
        if groups is not None:
            validate_queries(groups, len(s['bits']))
            # Conservatively count the disclosed TX parity and RX branch decision.
            s['leakage'] += 2*len(groups)
            self.last.update(reconciliation_leak_bits=s['leakage'],
                entropy_budget_bits=budget(len(s['bits']), s['qber'], p, s['leakage']))
            if budget(len(s['bits']), s['qber'], p, s['leakage']) < p['output_bits']:
                return self.abort('insufficient_entropy_budget')
            s['batch'] += 1
            return {'queries': groups, 'batch': s['batch']}
        corrected = s['reconciler'].bits
        salt, tag = s['verification']
        self.last.update(reconciliation_leak_bits=s['leakage'], corrected_bits=s['reconciler'].corrected_bits)
        if verification_tag(corrected, salt) != tag:
            return self.abort('verification')
        s['bits'], s['stage'] = corrected, 'verified'
        self.last['entropy_budget_bits'] = budget(len(corrected), s['qber'], p, s['leakage'])
        del s['reconciler'], s['verification']
        return {'verified': True, 'leak_bits': s['leakage']}

    def finish(self, key):
        if self.kma:
            self.kma.ingest(self.link['id'], self.state['session'], key,
                {**self.last, 'output_bits': len(key)*8})
        else:
            self.candidates[self.state['session']] = key
        self.state['stage'] = 'complete'
        self.last.update(state='complete', output_bits=len(key)*8, key_id=self.state['session'])

    def run_tx(self, session):
        with self.lock:
            self.arm(session)
            self.state['stage'] = 'transmitting'
            client = self.client_factory(self.link['rx'])
            def call(op, **fields):
                result = client.request(self.link['rx'], 'bb84', op,
                    {'link': self.link['id'], 'session': session, 'configuration_version': self.version, **fields})
                if 'aborted' in result:
                    if op == 'sample' and 'estimated_qber' in result:
                        qber, count = result['estimated_qber'], result.get('sample_bits')
                        if (type(qber) not in (int, float) or not 0 <= qber <= 1
                                or type(count) is not int or not 1 <= count <= self.p['raw_bits']):
                            raise ValueError('invalid public QBER estimate')
                        self.last.update(estimated_qber=qber, sample_bits=count)
                    reason = result['aborted']
                    raise RoundAbort(reason if reason in ABORT_REASONS else 'peer_abort')
                return result
            try:
                p, rng = self.p, self.rng
                raw = [rng.getrandbits(1) for _ in range(p['raw_bits'])]
                bases = [rng.getrandbits(1) for _ in raw]
                call('reserve')
                if self.stopped.wait(p['raw_bits']/p['raw_rate_bps'] + p['delay_seconds']):
                    raise RoundAbort('shutdown')
                remote = call('prepare', bits=raw, bases=bases)['detections_bases']
                if not isinstance(remote, list):
                    raise ValueError('invalid detections')
                indices = []
                for item in remote:
                    if not isinstance(item, list) or len(item) != 2:
                        raise ValueError('invalid detection')
                    i, basis = item
                    if type(i) is not int or not 0 <= i < len(raw) or type(basis) is not int or basis not in (0, 1):
                        raise ValueError('invalid detection')
                    indices.append(i)
                if len(set(indices)) != len(indices) or indices != sorted(indices):
                    raise ValueError('invalid detection order')
                a = [raw[i] for i, basis in remote if bases[i] == basis]
                self.last.update(raw_bits=len(raw), detected_bits=len(remote), sifted_bits=len(a))
                if call('sift', bases=bases)['sifted_bits'] != len(a) or len(a) < 2:
                    raise RoundAbort('insufficient_sifted_bits')
                sample = sorted(rng.sample(range(len(a)), max(1, int(len(a)*p['sample_fraction']))))
                estimate = call('sample', sample=[[i, a[i]] for i in sample])
                self.last.update(raw_bits=len(raw), detected_bits=len(remote), sifted_bits=len(a),
                                 estimated_qber=estimate['errors']/estimate['sample_bits'])
                errors, count = estimate['errors'], estimate['sample_bits']
                if type(errors) is not int or type(count) is not int or count != len(sample) or not 0 <= errors <= count:
                    raise ValueError('invalid estimate')
                if errors/count > p['qber_threshold']:
                    raise RoundAbort('qber')
                n = len(a)-len(sample)
                if budget(n, errors/count, p) < p['output_bits']:
                    raise RoundAbort('insufficient_entropy_budget')
                removed = set(sample)
                a = [b for i, b in enumerate(a) if i not in removed]
                salt = rng.randbytes(16)
                reply = call('reconcile', salt=salt.hex(), tag=verification_tag(a, salt))
                leakage, batch = 0, 0
                while 'queries' in reply:
                    groups = reply['queries']
                    validate_queries(groups, len(a))
                    if type(reply.get('batch')) is not int or reply['batch'] != batch+1:
                        raise ValueError('invalid parity query sequence')
                    batch += 1
                    leakage += 2*len(groups)
                    if budget(n, errors/count, p, leakage) < p['output_bits']:
                        raise RoundAbort('insufficient_entropy_budget')
                    reply = call('reconcile-parities', batch=batch,
                                 parities=[parity(a, indices) for indices in groups])
                if reply.get('verified') is not True or reply.get('leak_bits') != leakage:
                    raise ValueError('invalid reconciliation completion')
                self.last.update(reconciliation_leak_bits=leakage,
                                 entropy_budget_bits=budget(n, errors/count, p, leakage))
                seed = [rng.getrandbits(1) for _ in range(len(a)+p['output_bits']-1)]
                key = toeplitz(a, seed, p['output_bits'])
                tag = confirmation(key, session)
                if not hmac.compare_digest(call('privacy', seed=seed)['confirmation'], tag):
                    raise RoundAbort('key_confirmation')
                call('commit', confirmation=tag)
                self.finish(key)
                if self.kma:
                    self.last['kma_state'] = self.kma.synchronize(self.link['id'], session, self.link['rx'], client)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
                # Only locally defined reason codes are public, never exception text.
                reason = error.reason if isinstance(error, RoundAbort) else 'transport_failure' if isinstance(error, OSError) else 'protocol_failure'
                self.abort(reason)
                try:
                    call('abort')
                except (OSError, ValueError, RuntimeError):
                    pass
            finally:
                client.shutdown()
            return self.snapshot()
