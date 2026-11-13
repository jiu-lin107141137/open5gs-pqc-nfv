"""Low-QBER reconciliation, including errors clustered in old seven-bit blocks."""
import random

import pytest
from distributed_qkdn.config.quantum import parameters
from distributed_qkdn.node.quantum.bb84 import budget
from distributed_qkdn.node.quantum.postprocessing import verification_tag
from distributed_qkdn.node.quantum.reconciliation import Reconciler, parity, validate_queries


@pytest.mark.parametrize('seed', range(16))
def test_123_percent_qber_corrects_and_retains_256_bits(seed):
    rng = random.Random(seed)
    alice = [rng.getrandbits(1) for _ in range(1464)]
    bob = alice.copy()
    # Nine double errors defeat the old single-error-per-seven-bit correction.
    for block in rng.sample(range(len(alice)//7), 9):
        for i in (block*7, block*7+1):
            bob[i] ^= 1
    salt = rng.randbytes(16)
    tag = verification_tag(alice, salt)
    session = Reconciler(bob, 18/1464, salt, lambda values: verification_tag(values, salt) == tag)
    queries = session.next()
    leakage = 0
    batches = 0
    while queries is not None:
        validate_queries(queries, len(alice))
        leakage += 2*len(queries)
        batches += 1
        assert batches < 100
        queries = session.next([parity(alice, indices) for indices in queries])
    assert session.bits == alice
    assert session.corrected_bits == 18
    assert budget(len(alice), 18/1464, parameters({}), leakage) >= 256


def test_zero_error_requires_no_reconciliation_disclosure():
    alice = [0,1]*750
    session = Reconciler(alice, 0, b'1'*16, lambda values: values == alice)
    assert session.next() is None and session.corrected_bits == 0


def test_parity_response_validation():
    alice = [0]*1500
    bob = alice.copy()
    bob[0] = 1
    session = Reconciler(bob, .01, b'1'*16, lambda values: values == alice)
    assert session.next() is not None
    with pytest.raises(ValueError):
        session.next([2])
    for invalid in [[], [[-1]], [[0,0]], [[1500]]]:
        with pytest.raises(ValueError):
            validate_queries(invalid, 1500)
