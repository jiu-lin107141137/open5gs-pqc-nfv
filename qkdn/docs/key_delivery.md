# Synchronized key supply and SAE delivery

This opt-in stage adds direct-link KME synchronization, atomic allocation and SAE delivery. Existing fixture/native/shared-proxy experiments keep their earlier behavior. The public interface targets [ETSI GS QKD 014 V1.1.1 (2019-02), clauses 5–6](https://www.etsi.org/deliver/etsi_gs/QKD/001_099/014/01.01.01_60/gs_qkd014v010101p.pdf), not the later draft edition. This is a tested simulator profile, not certification or a full standards-conformance claim.

## Run

```bash
conda activate netSquid
OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" \
  python -m qkdn_simulator.experiments.key_delivery
```

The command starts a protocol-mode two-node simulation, one HAProxy process, two KME socket services and two SAE-facing HTTPS services. It generates disposable ML-DSA-65 test certificates and stops all its listeners/processes at completion. Output contains aggregate results and public handshake evidence, never returned key bytes or IDs.

For programmatic use, pass `KeyDeliveryRuntime(pki_directory, {'sae-A':'A', 'sae-B':'B'})` to `SimulationController`. Import it from `qkdn_simulator.communication.protocols.key_runtime`. Register each SAE certificate principal and its attached node in this mapping. PKI must contain those principals and all `node:<ID>` identities. `runtime.proxy.routes['etsi:A']` gives KME A's local HTTPS port after startup. Node-to-node routes and HTTPS routes use distinct frontend ports on the same HAProxy process.

## Boundaries

```text
SAE A -- HTTPS/ETSI 014 --> shared HAProxy --> KME A / KSA
SAE B -- HTTPS/ETSI 014 --> shared HAProxy --> KME B / KSA
KME A -- framed TCP ----> shared HAProxy --> KME B
```

Both channels use TLS 1.3, X25519MLKEM768 and mutual ML-DSA-65 authentication. HAProxy passes encrypted records through; it does not receive private keys. The receiving service checks certificate pins. Each SAE is accepted only by its registered KME, and only the SAE pair bound to an allocation can retrieve it. KME cooperation uses Kx-1-labelled framed socket messages, not REST. Those messages are simulator-specific procedures, not a claim of standardized Kx-1 wire interoperability.

The ETSI routes are:

| Route suffix under `/api/v1/keys/{peer_SAE_ID}/` | Methods | Purpose |
| --- | --- | --- |
| `status` | GET | Availability and delivery limits |
| `enc_keys` | POST, simple GET | Allocate new keys for the authenticated SAE and named peer |
| `dec_keys` | POST, single-ID GET | Retrieve the authorized counterpart by key ID |

Responses use UUID key IDs and Base64 material. POST retrieval accepts `key_IDs` objects; GET accepts one `key_ID`. Errors use JSON `message`. Unknown/unavailable retrieval IDs return 400; wrong recipients return 401; exhaustion or uncertain service outcomes return 503. Status advertises 256-bit keys, up to 16 keys/request and no multicast. Unsupported mandatory extensions are rejected. Optional extensions may be ignored.

The HTTP adapter intentionally supports one HTTP/1.1 request per connection, bounded headers/body and deadlines. It rejects duplicate JSON members/headers, chunked transfer, nonfinite values and invalid sizes/counts. It does not implement connection reuse, chunked messages, extension-bearing key-ID objects or general web application hosting. No other element-control REST routes were added.

## Key lifecycle and coordination

Each KME owns its local KMA pool. In key-delivery mode, a background worker per neighboring KME pair synchronizes candidates independently of SAE requests, with a 250 ms pause between bounded passes. Status/allocation requests can also trigger a pass. Each pass attempts at most 32 candidates and rotates past unmatched candidates so they cannot permanently block later matches. Peers compare a context-bound HMAC-SHA256 confirmation over protected sockets; raw key bytes are not sent by this synchronization procedure. Mismatches and missing peer copies remain unavailable.

For each pair, the lexicographically smaller node ID is the allocation coordinator. Requests originating at the other KME are forwarded over the same authenticated socket path. A coordinator lock serializes allocations in both directions. Only equal-sized, synchronized 256-bit blocks are eligible; blocks are not split or combined.

1. Local and remote matching copies become AVAILABLE after confirmation.
2. The coordinator reserves a local batch and sends a remote prepare containing source IDs, new output UUIDs and the authorized SAE pair.
3. The peer reserves its corresponding batch and acknowledges. A commit consumes those source blocks and creates local delivery grants.
4. After the commit acknowledgement, the coordinator consumes its own reserved blocks and creates matching grants. The requesting KME then returns its local grant to the master SAE.
5. The peer SAE retrieves its matching grant by UUID. Each grant is delivered once. Batch retrieval validates every requested key before consuming any.

Source states progress BUFFERED → AVAILABLE → RESERVED → CONSUMED. Expired active records become EXPIRED. Consumed/expired records drop their byte references and retain metadata. A bounded admission history prevents a deleted source ID from being readmitted. This is not secure memory erasure: Python and TLS/RPC buffers may retain copies.

Default expiry is 300 seconds. Pool expiry and grant cleanup are lazy, checked during relevant operations; no background reclamation deadline is claimed. Both transaction/admission history and grants are bounded; history exhaustion fails closed rather than discarding replay protection. A long-running service needs a durable retention/epoch design before it can safely recycle that history.

## Failures and remaining limits

Socket request replay uses the existing session sequence/digest cache. Prepare and commit operations are idempotent within the lifetime of the runtime. A conflicting transaction is rejected. A possibly executed allocation is never rolled back into the available pool: dropped acknowledgements, cancellation or peer failure leave reservations unavailable until expiry. If a commit succeeded remotely but its acknowledgement was lost, a peer grant can remain orphaned; it is not reallocated.

HTTPS clients must not automatically retry key delivery after an uncertain response. Delivery is consumed before the response is written. A lost HTTPS response may therefore lose keys; this implementation favors preventing reuse over recovery. Repeating an `enc_keys` call is a new allocation, while repeating a successful `dec_keys` retrieval fails. No exactly-once delivery across connection loss or restart is claimed.

There is no durable journal, restart reconciliation, multi-hop relay, multicast, key rotation service, physical QKD integration, or QKD-key-protected socket cipher in this stage. Restart with a new simulator instance/PKI; do not persist and reload these in-memory transactions as if recovery were implemented. Deterministically simulated material is research data, not production cryptographic entropy. Initial and ongoing transport protection remains PQC TLS.

## Validation

The netSquid suite passed 68 tests after this change. New checks cover:

- Real protocol generation and matching two-SAE HTTPS delivery through HAProxy, in both directions.
- Negotiated PQC TLS, wrong-recipient and wrong-KME certificate rejection.
- Invalid counts/sizes, mandatory extensions, duplicate JSON and unsupported transfer encoding.
- Key mismatch, exhaustion, concurrent opposite-direction allocation and atomic batch retrieval.
- Lost commit acknowledgements, idempotent commit replay, conflicting prepare, repeated retrieval, deleted-ID replay and expiry.
- Clean listener/process shutdown, plus the existing transport and simulator regression tests.

## Continuous seven-node dashboard

```bash
conda activate netSquid
OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" \
  python -m qkdn_simulator.dashboard --key-delivery --duration 3600 --port 8765
```

Open http://127.0.0.1:8765. Use a different port if an older dashboard is still running; existing processes do not pick up these changes automatically.

This mode runs seven nodes and eight QKD links along three paths: Alice–Relay-1–Relay-2–Bob, Alice–Relay-3–Bob, and Alice–Relay-4–Relay-5–Bob. The links use a mixture of abstract and protocol engines. Each node has a registered SAE, an ETSI listener and a protected socket listener, all routed through one shared HAProxy. Independent workloads request and verify matching keys for every directly linked pair and for the Alice–Bob trusted relay. Each defaults to 0.5 matching key pairs/second, with rate and pause/resume controls in the dashboard. These paths describe physical QKD connectivity; nonadjacent delivery uses trusted-node key relay. See [SAE controls and chat](sae_chat.md) for independent chat parties and VM setup.

The dashboard shows active pool keys, buffered/available/reserved/consumed/expired states, pending and completed local SAE grants, matching key-pair deliveries by link, unavailable attempts and errors, plus transport message/connection counts. A 503 is shown as unavailable rather than assumed to mean only exhaustion. Counters contain no key bytes or key IDs. Supply-ready totals count local copies; the delivery table counts matched pairs.

The workload periodically sweeps expired pools and grants. At the duration limit it stops generation, clients, ETSI services and its HAProxy process, retaining the final dashboard state until Ctrl-C. The original `--pqc` mode remains available without SAE supply, and omitting both flags retains fixture mode. The dashboard's existing loopback read-only snapshot route is observability only, not an element communication/control API.

Verification includes a seven-node run that delivers matching keys on all eight links, checks sanitized snapshots, and verifies process cleanup. Browser layout was not visually verified in this environment.

## Separate pools for each QKD link

Each node now owns a distinct KMA store for every configured QKD link, including parallel links to the same peer. `NodeConfig.key_pool_capacity_bits` specifies the capacity **per link**, rather than a shared node budget. A node with three links therefore has three independent pools, each with that configured capacity. An isolated node has no link pools.

Each pool maintains its own records, admission history, occupancy and lifecycle counts. A full pool cannot prevent admission on another link. Acquisition checks the configured link/peer association. Key IDs remain unique across a node's pools to keep socket ID lookup unambiguous. Atomic batch transitions can span parallel links to the same peer, without moving or combining their key material; cross-peer batches are rejected.

The node-level store interface aggregates the link stores for existing callers. ETSI status reports capacity for the requested peer's links only. The dashboard's node inspector displays per-link occupancy and available keys, while the top-level totals and lifecycle counts aggregate the node's pools. Delivery grants remain a separate collection with SAE-pair authorization.

Validation adds explicit checks for per-link capacity independence, parallel-link separation, wrong-peer admission, cross-peer reservation rejection, and consumption accounting isolated from other pools. The seven-node dashboard integration also passes with separate stores.

## Trusted-relay update

Nonadjacent SAE pairs are now supported through the [trusted-node relay protocol](trusted_relay.md). The earlier direct-link limitations describe the original supply implementation; its direct path remains unchanged. The continuous dashboard additionally delivers Alice–Bob keys and reports relay routes and hop consumption. Restart recovery and application-payload encryption remain unimplemented.

### Repeated requests and aging pools

Direct allocations and relay inventories now check candidate readiness at both endpoints over authenticated KME sockets (`check_ready`, batches of at most 32 IDs). Only mutually available copies are selected, preferring recently generated material to reduce expiry during preparation. One-sided uncertain reservations are never released or reused by this check. Readiness remains a snapshot, so concurrent reservation or expiry can still reject preparation.

`tests/relay_soak.py` exercises alternating-direction ETSI relay delivery across an idle interval and multiple short key-expiry cycles. This is not a multi-hour endurance guarantee. Admission, transaction, relay-session and replay histories still have finite fail-closed bounds; reaching those limits requires a new simulation session. No automatic clearing of safety history is performed.

### Stage 1: indexed active state

Normal operations no longer scan retained key history. Each link pool maintains buffered, ready and reserved indexes, reservation groups, and incremental state counters. Expiration uses a creation-time min-heap with the lifecycle TTL applied at lookup, so changing TTL remains supported. Terminal/deleted entries are removed from active indexes; stale heap entries are compacted against the live set, not historical records. Explicit diagnostic `records()` calls still return history.

SAE grants similarly maintain pending-grant indexes, expiry queues and delivered/expired counters. Dashboard summaries use these counters. Admission fingerprints, terminal records, transactions and replay evidence are retained unchanged. Stage 1 removes history-length-dependent scans from these hot paths; it does not implement history retention, durable recovery or unlimited operation. Active-pool scans, sorting, per-link aggregation and CPU work on the single event loop still cost time.

Local benchmark: `PYTHONPATH="$PWD" python tests/index_benchmark.py` keeps 32 ready keys and measures expiry, buffered/ready lookup, summary, admission and deletion as history increases. This is a microbenchmark rather than an end-to-end throughput guarantee.
