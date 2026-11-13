"""Bounded Cascade-style parity reconciliation, with independent endpoint data.

Shuffled partitions, bisection and look-back correct errors using public parity
queries. This research variant is not a production Cascade implementation or a
finite-key security proof. Verification is mandatory before privacy amplification.
"""
import random


def parity(values, indices):
    result = 0
    for index in indices:
        result ^= values[index]
    return result


def validate_queries(groups, n):
    if not isinstance(groups, list) or not 1 <= len(groups) <= 256:
        raise ValueError('invalid parity query count')
    total = 0
    for group in groups:
        if not isinstance(group, list) or not group or any(type(i) is not int or not 0 <= i < n for i in group) or len(set(group)) != len(group):
            raise ValueError('invalid parity indices')
        total += len(group)
    if total > 16384:
        raise ValueError('parity batch exceeds bound')


class Reconciler:
    def __init__(self, measured, qber, salt, verified):
        self.bits = measured.copy()
        self.rng = random.Random(int.from_bytes(salt, 'big'))  # Public shuffle only.
        self.initial_block = min(128, max(8, int(.73/max(qber, .001))))
        self.verified = verified
        self.remote = {}
        self.flow = self.correct()
        self.waiting = None
        self.corrected_bits = 0

    def ask(self, groups):
        missing = list(dict.fromkeys(tuple(group) for group in groups if tuple(group) not in self.remote))
        batch, total = [], 0
        for group in missing:
            if batch and (len(batch) == 256 or total+len(group) > 16384):
                answers = yield [list(g) for g in batch]
                self.remote.update(zip(batch, answers))
                batch, total = [], 0
            batch.append(group)
            total += len(group)
        if batch:
            answers = yield [list(g) for g in batch]
            self.remote.update(zip(batch, answers))
        return [self.remote[tuple(g)] for g in groups]

    def next(self, answers=None):
        if self.waiting is not None:
            if not isinstance(answers, list) or len(answers) != len(self.waiting) or any(type(v) is not int or v not in (0,1) for v in answers):
                raise ValueError('invalid parity response')
        elif answers is not None:
            raise ValueError('unexpected parity response')
        try:
            self.waiting = self.flow.send(answers)
            return self.waiting
        except StopIteration:
            self.waiting = None
            return None

    def correct(self):
        blocks, membership = [], [[] for _ in self.bits]
        if self.verified(self.bits):
            return
        for iteration in range(8):
            order = list(range(len(self.bits)))
            self.rng.shuffle(order)
            size = min(len(order), self.initial_block*(2**iteration))
            dirty = set()
            for start in range(0, len(order), size):
                indices = order[start:start+size]
                ident = len(blocks)
                blocks.append(indices)
                dirty.add(ident)
                for index in indices:
                    membership[index].append(ident)
            while dirty:
                ids = sorted(dirty, key=lambda i: (len(blocks[i]), i))
                dirty.clear()
                remote = yield from self.ask([blocks[i] for i in ids])
                occupied, active = set(), []
                for ident, target in zip(ids, remote):
                    group = blocks[ident]
                    if parity(self.bits, group) == target:
                        continue
                    if occupied.intersection(group):
                        dirty.add(ident)  # Recheck after overlapping corrections.
                    else:
                        active.append(group)
                        occupied.update(group)
                while active:
                    pending = []
                    for group in active:
                        if len(group) == 1:
                            index = group[0]
                            self.bits[index] ^= 1
                            self.corrected_bits += 1
                            dirty.update(membership[index])
                        else:
                            pending.append(group)
                    if not pending:
                        break
                    halves = [g[:len(g)//2] for g in pending]
                    targets = yield from self.ask(halves)
                    active = [left if parity(self.bits, left) != target else group[len(group)//2:]
                              for group, left, target in zip(pending, halves, targets)]
            if self.verified(self.bits):
                return
