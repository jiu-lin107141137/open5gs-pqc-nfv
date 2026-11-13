# Trusted-node relay

The key-delivery runtime now handles SAE pairs without a direct QKD link. Endpoint requests still use ETSI 014 HTTPS; relay coordination and ciphertext forwarding use framed PQC TLS sockets through the single shared HAProxy. No new REST control endpoint was added.

The implementation follows the trusted-node hop-by-hop concept described in [ITU-T Y.3803, section 8.2.3](https://www.itu.int/rec/T-REC-Y.3803/en). It is a simulator-specific protocol, not a full Y.3803 conformity claim. Each intermediate KME learns the endpoint key and must be trusted. Metadata is protected by TLS; key material additionally uses one-time pads drawn from separate link keys. Simulated key entropy and computational TLS authentication do not establish information-theoretic security for this implementation.

## Run and observe

```bash
conda activate netSquid
OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" \
  python -m qkdn_simulator.dashboard --key-delivery --duration 3600 --port 8765
```

Open http://127.0.0.1:8765. Restart an old process to load this version. Alongside the eight adjacent-link workloads, the dashboard now requests matching keys for Alice's and Bob's SAEs. The delivery table includes an `Alice–Bob relay` row. The protected-communication panel displays the last selected route, progress/outcome, completed keys, failed attempts and actual consumed local blocks per link.

Possible routes include Alice–Relay-3–Bob, Alice–Relay-1–Relay-2–Bob and Alice–Relay-4–Relay-5–Bob. Adjacent pairs continue using the existing direct allocation protocol; the new relay path is used for nonadjacent pairs. The reverse direction and batches of up to 16 endpoint keys are supported.

## Selection and isolation

The source KME performs bounded route planning using the configured public topology and socket inventory queries. It does not read other KMEs' private stores. Candidate routes have no repeated nodes, at most eight nodes, and are limited to 64 discovered paths / 2048 search expansions. Inventories contain identifiers, not material, and inspect up to 32 available 256-bit blocks per directed link after peer synchronization.

Only routes with enough synchronized resources on every hop qualify. The planner prefers fewer hops, then a larger observed bottleneck inventory. Parallel links remain separate and each selected hop specifies its exact link pool. Inventory is advisory: a concurrent allocation may win a reservation before relay preparation. Such a relay fails closed; no global distributed lock or optimal-routing claim is made.

## Per-key consumption

For each delivered endpoint key:

- The first link supplies **two blocks**: one endpoint-key seed and one independent hop pad. Both local copies of both blocks are consumed.
- Each remaining link supplies **one pad block**, consumed at both ends.
- The source XORs the seed with its first-hop pad. Each intermediate node decrypts with its incoming pad and re-encrypts with its outgoing pad. The first intermediate also retires its copy of the seed block.
- The final KME creates the slave's authorized grant; its acknowledgement returns through the hop chain. Only after that acknowledgement does the source create its master grant.

For Alice–Relay-3–Bob, one matching endpoint key costs three distinct link blocks: two on Alice–Relay-3 and one on Relay-3–Bob. The dashboard reports six consumed **local copies** across the three nodes. The two endpoint SAE grants contain the same 256-bit key; their retrieval is not an additional link-pad operation.

## Transactions and failures

Before forwarding, the source prepares a plan at every participant. Each node validates the route, SAE bindings, link membership, key sizes and authenticated source, then reserves its own incident blocks. Forwarding accepts only the planned predecessor. The output UUIDs and request details are bound to the transaction. Replaying the same completed forwarding message acknowledges it without consuming another block; a conflicting replay fails.

An uncertain prepare, disconnect, timeout, cancellation or lost final acknowledgement never returns reserved blocks to availability. Already consumed blocks stay consumed; unused reservations expire under the existing TTL policy. The runtime does not switch to another route midway through a possibly executed transaction. A later independent request can select another route using different keys.

If the destination commits but the source loses the acknowledgement, an orphaned destination grant can remain until expiry; the master receives an error. No automatic HTTPS retry, durable journal, crash recovery, distributed rollback or guaranteed delivery across failures is implemented. In-memory replay history is bounded, including 10,000 relay sessions per KME. A full history fails closed.

Relay status for nonadjacent SAE pairs conservatively reports whether at least one key can be established on demand (0 or 1), not an exact count of pre-stored endpoint keys. It is not a capacity-planning metric. Relay inventory/control messages may traverse the shared proxy directly between registered KMEs; key-bearing forwarding follows only the selected QKD-adjacent hop sequence.

## Validation

Tests cover matched endpoint delivery, exact hop consumption, depleted-route selection of an alternate path, reverse-direction batches, wrong source/predecessor rejection, conflicting/idempotent replay, concurrent requests, partial prepare, expired reservations and lost final acknowledgement. The seven-node dashboard test verifies real Alice–Bob ETSI HTTPS delivery over HAProxy and the protected socket relay path.

Relay pads now use simulated QKD keys. General application payload encryption with the delivered keys remains unimplemented. Python bytes are not securely erased, and this remains a research simulation with in-memory trusted components.
