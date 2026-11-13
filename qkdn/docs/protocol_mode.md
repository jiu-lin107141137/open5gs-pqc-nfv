# Milestone 2: BB84-inspired protocol mode

Implemented as a bounded, local single-process simulation using Python 3.10. Both engines implement the same `QKDEngine` contract and return `QKDKey`; an aborted protocol batch returns `None`. KMA records remain unsynchronized BUFFERED candidates. No Milestone 3 transport or Milestone 4 key-management procedure is enabled.

## Basis and implementation choices

[Y.3802 (2020), Amd.1 (2023)](https://www.itu.int/rec/T-REC-Y.3802-202311-I!Amd1/en), clauses 7.1 and 8.1, describes distillation and Qdist. [Y.3803](https://www.itu.int/rec/T-REC-Y.3803/en) §8.1 describes paired QKD-key output. These motivate the stages and boundaries; they do not mandate this simulator's algorithms, numeric defaults, message format or privacy budget. [Lo, Method for decoupling error correction from privacy amplification](https://arxiv.org/abs/quant-ph/0201030) is a primary research reference for distinguishing reconciliation and privacy amplification; its security theorem is not claimed for this model.

1. Raw observations: independently selected Alice/Bob bases and Alice bits. Matching bases produce a Bob bit with configurable independent bit-flip noise; mismatched bases produce random measurements. Detection is independent Bernoulli loss. No photon-number, detector, optical, entanglement, eavesdropper or device side-channel model.
2. Basis reconciliation and sifting: exchange Alice bases and Bob detected indices/bases; each peer independently selects its retained bits.
3. Parameter estimation: randomly sample sifted positions without replacement, disclose sample bits and compare. Remove all sampled bits. Abort above `qber_threshold` or with insufficient sifted data.
4. Error correction: trim the unsampled data to seven-bit blocks. Alice sends three-bit Hamming syndromes; Bob corrects up to one error per block from the syndrome difference. Multi-error blocks can miscorrect and require verification. This is not Cascade or LDPC, and it is not claimed to be an efficient QKD reconciliation protocol.
5. Verification: exchange a salted SHA-256 digest truncated to 128 bits and an authenticated success/failure response. Abort on failure. Digest collision resistance is computational; the final equality assertion is an internal simulator check, not a protocol message leaking the key.
6. Privacy amplification: independently multiply each reconciled vector by the same seeded binary Toeplitz matrix over GF(2). Produce the configured byte-aligned block size only when the heuristic budget permits; otherwise abort. Unused budget is discarded, not buffered for later batches.

Heuristic output budget: `floor(n * (1 - h2(min(0.5, estimated_qber + estimation_margin)))) - syndrome_bits - 128 - privacy_margin_bits`, clamped to zero. Here n excludes sampled bits and the discarded partial block; syndrome_bits is three per seven-bit block. This formula has NO finite-key/composable security interpretation. The fixed estimation margin is not a statistical confidence bound. Public transcript lengths and feedback are not a complete adversarial leakage proof. Secret-rate claims must not be drawn from this estimate.

## Simulated authenticated post-processing

Every one of the eight public exchanges has an HMAC-SHA256 over canonical JSON containing link/batch/direction context, sequence, stage and payload. Independent sender/receiver counters reject replay and unexpected order; tags reject unauthenticated modifications. Authentication failures produce no output. Tests tamper with every stage and replay a previous batch. The optional message filter is a test fault injector.

The PSK is deliberately derived from the public simulation seed and link ID. It is reproducible, not secret, and provides NO protection against an actual attacker. HMAC checks exercise protocol failure behavior only. Authentication tag overhead is counted as 256 bits per message, not OTP consumption; no QKD pool pays for these fixture tags. No secure bootstrap, PSK rotation, PQC authentication, TLS, actual TCP, or interoperability is implemented. There is no fallback from a secure transport to this fixture: the engine itself is explicitly a simulation.

## Configuration and scheduling

```python
from qkdn_simulator import LinkConfig, ProtocolConfig
link = LinkConfig("AB", "A", "B", engine="protocol",
                  block_size_bits=256,
                  protocol=ProtocolConfig(raw_bits=4096,
                                          raw_rate_bps=100_000,
                                          bit_error_probability=0.001))
```

Default detection probability 1, sample fraction 0.2, QBER threshold 0.11, estimation margin 0.01 and privacy margin 64 bits are project choices. Zero default noise provides a reproducible baseline. Batches are bounded to 128–16384 raw observations; this bounds synchronous CPU work in the event loop. Scheduling uses `raw_bits/raw_rate_bps`, not the abstract `secret_key_rate_bps`; processing time, configured delay and backpressure are additional. Abort/unavailable opportunities still consume their scheduled interval. No promise of hard real-time timing is made.

Per-link independent seeded randomness controls availability, observations, sampling and privacy seeds. Fixed-seed attempts reproduce results, but elapsed run duration may yield different attempt counts. Statistics expose only counts, estimated QBER, leakage budget and abort reasons. Raw bits, final keys, public transcripts and tags are never logged. Failed-batch arrays go out of scope; Python memory zeroization is not guaranteed.

Run `conda run -n netSquid python -m qkdn_simulator.experiments.protocol`. Its output reports candidate generation, not authorized application key supply.

## M3 transport update

`generate_async` drives the same protocol calculation using awaited TLS-backed exchanges. Public payloads reach the matching module ingress through TCP and ACKs. In this mode deterministic HMAC fixtures are bypassed; metadata marks `authentication_simulated=0`. TLS costs are not represented by the old fixture tag-bit counter. Both modes still generate research data and use the same heuristic privacy budget. See [native transport](pqc_transport.md).
