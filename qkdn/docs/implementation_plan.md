# Milestone plan

0. Completed architecture baseline: inspect existing scaffolding; read six official documents; record source hashes, reference points, key models, boundaries and explicit gaps. Full normative conformance assessment remains open.
1. Implement only real-time abstract core, validated arbitrary topology, separated KM roles, buffered acquisition, bounded stores/queues, shutdown, metrics and Python 3.10 tests. No authenticated acquisition claim.
2. Implemented: BB84-inspired observations, sifting, estimation, syndrome reconciliation, verification and Toeplitz amplification, with simulation-only HMAC transcript validation. See protocol_mode.md for security limits.
3. Implemented native TCP/PQC path with verified mutual TLS and bounded RPC. HAProxy/oqs-provider reproduction remains blocked/unverified; see pqc_transport.md.
4. Deferred: authenticated KMA synchronization, relay, KSA supply, lifecycle and recovery.
5. Deferred: operational control/FCAPS and verified ETSI HTTPS API.
6. Deferred: research sweep and measured transport/failure experiments.

The user authorized M3 after M2 and the dashboard addition. Do not advance to M4 automatically. Acceptance: matching generated material/IDs, disjoint link identities, seeded reproducibility, monotonic pacing, availability/delay, concurrent pool bounds, duplicate conflicts, no false synchronization, exception propagation and cancellation cleanup. Execute using the existing netSquid conda Python 3.10, without interpreter upgrades.
