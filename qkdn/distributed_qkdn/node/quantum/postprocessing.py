"""Research BB84 postprocessing primitives; no finite-key security proof."""
import hashlib
from typing import List

def syndrome(bits: List[int]) -> int:
    """Three-bit Hamming syndrome for a seven-bit block."""
    if len(bits) != 7:
        raise ValueError("syndrome requires seven bits")
    result = 0
    for position, bit in enumerate(bits, 1):
        if bit:
            result ^= position
    return result


def reconcile(bits: List[int], syndromes: List[int]) -> List[int]:
    """Correct at most one error per seven-bit block; verification is mandatory."""
    if len(bits) != 7 * len(syndromes):
        raise ValueError("syndrome count mismatch")
    corrected = bits.copy()
    for block, remote in enumerate(syndromes):
        offset = block * 7
        error = syndrome(corrected[offset:offset + 7]) ^ remote
        if error:
            corrected[offset + error - 1] ^= 1
    return corrected


def verification_tag(bits: List[int], salt: bytes) -> str:
    return hashlib.sha256(salt + bytes(bits)).digest()[:16].hex()


def toeplitz(bits: List[int], seed: List[int], output_bits: int) -> bytes:
    """Binary Toeplitz matrix: T[i,j] = seed[n-1+i-j]."""
    if output_bits <= 0 or output_bits % 8 or len(seed) != len(bits) + output_bits - 1:
        raise ValueError("invalid Toeplitz dimensions")
    n = len(bits)
    vector = sum(bit << j for j, bit in enumerate(bits))
    row = sum(seed[n - 1 - j] << j for j in range(n))
    mask = (1 << n) - 1
    result = bytearray(output_bits // 8)
    for i in range(output_bits):
        bit = (row & vector).bit_count() & 1
        result[i // 8] |= bit << (7 - i % 8)
        if i + 1 < output_bits:
            row = ((row << 1) & mask) | seed[n + i]
    return bytes(result)
