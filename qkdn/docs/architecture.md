# Architecture baseline — Milestone 0

Reviewed 2026-10-17. No standards compliance or cryptographic security is claimed.

## Authoritative sources

- [Y.3800-201910-I!!](https://www.itu.int/rec/dologin_pub.asp?lang=e&id=T-REC-Y.3800-201910-I%21%21PDF-E&type=items); SHA256 `f346f727f0625f2c5ff4be0fd859d32cc47981c594cd16866ab14ad9868c3d4b`.
- [Y.3801-202004-I!!](https://www.itu.int/rec/dologin_pub.asp?lang=e&id=T-REC-Y.3801-202004-I%21%21PDF-E&type=items); SHA256 `4b8bb78637815c635703b8c03e06797f826b0eb98e697457a25ed8c33d1e36c9`.
- [Y.3802-202012-I!!](https://www.itu.int/rec/dologin_pub.asp?lang=e&id=T-REC-Y.3802-202012-I%21%21PDF-E&type=items); SHA256 `586aff6c0ffba6b44c6399c7c0e824cf7fbef12422fd73bb97c3e536e3157c14`.
- [Y.3803-202012-I!!](https://www.itu.int/rec/dologin_pub.asp?lang=e&id=T-REC-Y.3803-202012-I%21%21PDF-E&type=items); SHA256 `c78e0b77e08d4d5d3250ec83dd4cfefa216a7edbf7096a87e3d284b49505b5ac`.
- [Y.3802-202311-I!Amd1!](https://www.itu.int/rec/dologin_pub.asp?lang=e&id=T-REC-Y.3802-202311-I%21Amd1%21PDF-E&type=items); SHA256 `3c8da0d63c687d7bb2b78b344a3585689b615e409261cf6c8264ddd759e28e9a`.
- [Y.3803-202311-I!Amd1!](https://www.itu.int/rec/dologin_pub.asp?lang=e&id=T-REC-Y.3803-202311-I%21Amd1%21PDF-E&type=items); SHA256 `b2eb36ed9cddd51e703b5145aa40c198186f9f8f96bc52dc7756ecb2da4474b9`.

The downloads include amendment text with the underlying recommendation. Y.3802 Amd.1 adds Mx; Y.3803 Amd.1 updates Figure 2 and corrects relay wording. This baseline targets the requested editions, not a claim that later revisions do not exist.

## Components and boundaries

Y.3800 clauses 8–9 motivate distinct quantum, key-management, control and management layers and a user service boundary. Each QKDNode owns logical QKD modules, a KeyManager and runtime state. Network is a passive topology container. SimulationController alone creates objects and schedules real elapsed time in one asyncio loop; it is not the standards' QKDN controller.

KeyManager composes KMA (acquisition/storage now; formatting, synchronization, authentication, relay and lifecycle later), KSA (explicit unavailable service now; authorized requests, synchronization, integrity checks and supply later), and KM control/management. See Y.3802 §7.2 and Y.3803 §7.1. A QKDNController will contain separate session, routing, configuration, policy and access controls (§7.3); a separate QKDNManager will contain fault, configuration, accounting, performance and security functions (§7.4). These are role declarations in M1, not implemented control or FCAPS procedures. Neither receives secret storage access through the simulation metrics interface.

## M1 execution contract (project choices)

Arbitrary configured node/link counts, including isolated nodes and parallel links. Topology is constructed dynamically from configuration before start; live topology edits are deferred. Each link has independently seeded abstract generation and two bounded endpoint queues. Generation takes block_bits/rate seconds, followed by delivery delay. Backpressure and delay reduce achieved throughput; no catch-up bursts. Availability is a seeded Bernoulli decision per generation opportunity. Measurements use monotonic time; byte material and availability decisions are reproducible per link, elapsed timing is not deterministic.

Internal queues and direct acquisition are simulation fixtures, NOT implementations of Kq-1 or any classical reference point. M1 deliberately leaves the project's actual-TCP requirement unmet until M3. Acquired records remain BUFFERED and unsynchronized; they cannot be supplied as authenticated KMA keys. Full pools reject new blocks with counters; peer pools can diverge, so equality of generated material does not prove synchronized storage. No relay, reservation, consumption or API is enabled.

One task per link plus one consumer per module; no threads. Cancellation joins every owned task, clears pending queues and updates runtime status. Worker exceptions terminate run() and propagate after cleanup. Stores are bounded and return immutable records. SimulationController is single-use, preventing identifier reuse on restart.

## Fidelity extension

An engine protocol produces QKDKey records and metadata. Both abstract and protocol modes are implemented as of M2. Protocol mode models raw observations, basis reconciliation, sifting, estimation, correction, verification and privacy amplification with the same output type. See [protocol design](protocol_mode.md). The earlier M1 execution contract above remains the baseline for abstract mode; protocol batches use raw-bit pacing and may abort without output. Both are research simulations; seeded bytes cannot establish IT-security (Y.3801 Req_Q.1).

## M3 implementation update

The M1 fixture execution contract above remains selectable. Passing `TCPRuntime` now routes implemented classical acquisition and protocol exchanges through one shared native mutual-PQC TLS listener, with logical endpoint routing and bounded persistent per-node clients. Startup verifies identities before generation; shutdown uses explicit stop signals and closes transport before joining workers. See [current coverage and security limits](pqc_transport.md). The supplied HAProxy runbook has been reviewed; its separate deployment stack remains unavailable for local validation.
