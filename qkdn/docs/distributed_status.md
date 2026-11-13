# Distributed QKDN: architecture and verified baseline

Status recorded on **12 November 2026**. This document describes the current
implementation and the tests reported by the operator, rather than a future plan.

Progress saved on **13 November 2026** for teammate handoff. Start with the
[fresh Docker migration and integration guide](migration_handoff.md).
Checkpoint source fingerprints are in `docs/checkpoints/source-20261113.sha256`.

## Runtime architecture

The network manager and each node run independently. The distributed runtime uses
blocking sockets, threads and subprocesses; it has no asyncio simulation scheduler.
Each entity has its own credentials, persistent state and HAProxy process. Docker
containers use Ubuntu 24.04 with a separately built OpenSSL 3.5/Python environment.

```mermaid
flowchart LR
    SAEA[SAE-A] -->|PQC HTTPS through A HAProxy| A[Node A: QKD + KM]
    A <-->|PQC RPC through destination HAProxy| B[Node B: QKD + KM]
    B <-->|PQC RPC through destination HAProxy| C[Node C: QKD + KM]
    SAEC[SAE-C] -->|PQC HTTPS through C HAProxy| C
    M[Network manager + HAProxy] -->|Control, generation and relay plans| A
    M --> B
    M --> C
    A -->|Authenticated telemetry| M
    B -->|Authenticated telemetry| M
    C -->|Authenticated telemetry| M
    D[Read-only dashboard] -->|Local HTTP viewer| M
```

Remote traffic enters the destination entity's HAProxy using TCP TLS passthrough;
the backend verifies mutual TLS, certificate identity and negotiated PQC policy.
The verified policy is TLS 1.3, X25519MLKEM768 key agreement and ML-DSA-65 signatures.
Outbound traffic targets the remote proxy directly. Local worker pipes and
in-process KM calls do not pass through HAProxy.

Each node composes a QKD module and a key manager (KM). KM contains distinct KMA,
KSA and control components. KMA acquires/synchronizes QKD keys and manages link
inventory; KSA authorizes SAE pairs and creates/retrieves application-key grants.
The controller selects routes and policies but receives no raw keys.

| Responsibility | Implementation |
| --- | --- |
| Manager runtime and admission | `distributed_qkdn/manager/service.py`, `relay.py` |
| Continuous generation and link agreements | `manager/generation.py`, `manager/links.py`, `node/control/links.py` |
| BB84 and private RX measurement worker | `node/quantum/` |
| Durable lifecycle, direct delivery, trusted relay | `node/km/` |
| Metadata-only reconciliation | `manager/recovery.py`, `node/km/recovery.py` |
| ETSI HTTPS and independent SAE clients | `node/interfaces/etsi014.py`, `clients/sae/` |
| Telemetry and browser viewer | `manager/telemetry.py`, `manager/dashboard/` |
| Chat and persistent SAE adapters | `clients/chat/`, `clients/sae/worker.py` |
| Bundles and Docker preparation | `deployment/` |

Paths in this table are relative to `distributed_qkdn/` after the first row.

## Implemented behavior

### QKD links and controller control

Each link has independent TX/RX sessions, randomness and channel parameters. RX
locks measurement bases before reconstruction/measurement. Trusted simulation
messages describe prepared states; the RX worker applies loss/noise and measures.
Classical exchanges perform sifting, QBER estimation, reconciliation, verification
and privacy amplification. Successful results enter the local KMA.

The controller establishes, pauses, resumes and stops links. Versioned channel
updates activate at agreed round boundaries; journaled runtime settings override
bootstrap JSON edits. Established running links generate continuously, with pool
target/resume hysteresis. Start order is unrestricted; disconnected services retry
readiness rather than requiring the manager to launch the nodes.

### Keys, SAE supply and relay

SQLite stores candidate, prepared, available, reserved, consumed, uncertain and
expired key states, transaction plans and grants. Default per-link capacity is
160,000,000 bits (20 decimal MB) at each endpoint, excluding SQLite metadata and
journals. Candidates, prepared records and reservations are conservatively
quarantined on restart; consumed keys never become available again.

Direct SAE delivery reserves matching local/remote link copies. Nonadjacent
delivery uses a controller-authorized trusted-node relay. A one-key A–B–C relay
uses three distinct 256-bit link blocks, consuming six local copies. Intermediate
nodes are trusted and see the relayed secret; they do not grant it to their SAEs.
Successful grant retrieval is one-time. Failed or ambiguous transactions are never
automatically retried with a new transaction.

Relay admission is bounded to eight active/waiting requests, with a two-second
wait before transaction creation. Rejection at admission reserves no keys. Public
failure codes are allowlisted; arbitrary peer exception text is not propagated.

### Automatic recovery

A worker sweeps every 30 seconds, using bounded pages rather than full inventories.
It compares exact IDs, never inferring missing keys from truncated peer pages.
Available copies older than the grace period are quarantined if the peer copy is
missing or terminally unavailable. Offline peers, young keys and active peer
reservations are not treated as evidence of loss. Node boot changes reset scans
for incident links. Large/busy inventories can take multiple sweeps.

Old durable uncertain relay plans trigger retirement of ready orphan grants and
quarantine of remaining reservations. Direct delivery recovery requires a durable
uncertain source journal and an exact matching plan at each endpoint, with a
60-second grace after first observation. Recovery never promotes uncertain keys,
recreates consumed material, or reissues a response that might already have been
delivered. Delivered grants and consumed keys retain their terminal states.

### Monitoring and application integration

The dashboard shows topology, node freshness, link parameters/QBER, generation,
key lifecycle, SAE activity, relay outcomes and recovery counters/timestamps.
Paired link inventories share one lifecycle row; mismatched counts are labeled.
Successful recovery sweeps represent bounded checks, not a complete inventory
audit. Monitoring counters/history are scoped to process lifetimes.

Console chat uses fresh ETSI-delivered keys for AES-GCM messages and a separate
mutually authenticated PQC peer channel through per-party HAProxy. Durable key-ID
tombstones prevent repeated use. Persistent SAE mode reuses one container/Python
worker per party, with private bounded correlated stdin/stdout IPC and Docker
logging disabled. Workers reuse TLS identity setup but open a fresh PQC HTTPS
connection per request. A broken worker does not restart or resend automatically.

## Deployment layout in the current VM

| Deployment | Entities | Dashboard on VM |
| --- | --- | --- |
| `qkdn-docker` | Manager, A/B/C, dashboard proxy | `http://127.0.0.1:18767` |
| `qkdn-direct` | Manager, A/B, dashboard proxy | `http://127.0.0.1:18768` |
| `qkdn-expiry` | Separate short-TTL manager, A/B, dashboard proxy | `http://127.0.0.1:18769` |
| `qkdn-relay-expiry` | Separate short-TTL manager, A/B/C, dashboard proxy | `http://127.0.0.1:18770` |
| `qkdn-diamond` | Separate manager, A/B/C/D, dashboard proxy | `http://127.0.0.1:18771` |

Every manager/node container includes its own HAProxy. The separate dashboard
container forwards the loopback viewer. SAE containers are one-shot or remain
alive only for the lifetime of a persistent chat command. They are not additional
permanent KMEs. Chat Alice/Bob themselves run as independent host processes.

These Compose projects can coexist with isolated networks, credentials and named
volumes. The direct project can remain stopped during relay/chat testing. Generated
bundles contain source snapshots: edit source, stop the relevant project, refresh
using `scripts/update_docker_sources.py`, then start it again. Preserve volumes;
do not use `down -v` for an ordinary update.

## Verified baseline

The latest operator-run expanded regression reported **sixteen of sixteen checks passed**,
covering relay/chat, expiry, controller restart, dynamic channel changes and
interrupted configuration recovery and eight-node alternate routing. Preflight
started/waited for all four selected projects.
The saved summary path is:

`dist/regression/20261112T153602Z-efa91668/summary.json`

The preceding fifteen-check result is at
`dist/regression/20261112T142722Z-cb1f024c/summary.json`.

The preceding thirteen-check startup-mode result is at
`dist/regression/20261112T131056Z-505e41d3/summary.json`.

That run also verified `--start-required` starting only the three selected projects.
The earlier thirteen-check run is at
`dist/regression/20261112T121320Z-87ae1fc5/summary.json`.

The preceding twelve-check result is at
`dist/regression/20261112T113808Z-31b20943/summary.json`.

The preceding eleven-check result is at
`dist/regression/20261112T110514Z-b60509e5/summary.json`.

The earlier nine-check baseline remains recorded at
`dist/regression/20261112T094948Z-a2fedea3/summary.json`.

This documentation uses the terminal results supplied by the operator. The saved
private report was not independently opened during this documentation update.

| Regression check | Reported result |
| --- | --- |
| Relay delivery and graceful B restart | Passed |
| Interrupted reservation / SIGKILL quarantine | Passed |
| Relay prepare/forward crash recovery | Passed |
| Lost acknowledgments and automatic orphan retirement | Passed |
| Asymmetric inventory recovery with healthy control key | Passed |
| Persistent bidirectional encrypted chat | Passed |
| Persistent chat during B outage and after recovery | Passed |
| SAE worker death after allocation/retrieval | Passed |
| Persistent chat load | Passed |
| Isolated KM expiry (temporary DB, synthetic keys) | Passed |
| SAE HTTPS expiry (dedicated short-TTL A–B deployment) | Passed |
| Key expiry during delayed relay forwarding | Passed |
| Controller stop/start during active persistent chat | Passed |
| Dynamic loss/noise changes during persistent chat | Passed |
| Interrupted channel activation, node restart and reconciliation | Passed |

Direct A–B delivery prepare/commit failure recovery also passed a separate
operator-run Docker test. It was not included in the fifteen-check run. Use the
regression runner's `--include-direct` option to include it in future full runs.

### Example measured workloads

These are individual VM runs, not general performance guarantees. Payloads were
128 bytes, directions alternated and concurrency was two.

| Workload | Delivered | Mean message latency | Throughput |
| --- | --- | --- | --- |
| One-shot SAE, 100 messages | 100/100 | 2,491.54 ms | 0.801 msg/s |
| Persistent SAE, 100 messages | 100/100 | 594.92 ms | 3.358 msg/s |
| Persistent SAE with resource sampling, 1,000 messages | 1,000/1,000 | 631.41 ms | 3.165 msg/s |

In the persistent 100-message run, allocation key-delivery latency averaged
362.19 ms and retrieval averaged 11.83 ms. Key-delivery latency means **complete
key response received minus HTTP request send start**, measured inside the SAE.
It excludes Docker startup, identity setup, TCP/TLS establishment and JSON decoding,
but includes transmission, KME processing, controller waiting and relay work.
It is not pure propagation latency or BB84 generation time.

End-to-end message latency includes application/key-delivery/transport overhead.
Persistent worker startup occurs before workload measurement and is recorded
separately. Phase timings overlap and must not be summed indiscriminately.

## Remaining limitations and work

All three expiry checks passed as part of the expanded twelve-check Docker run. The isolated
KM scenario covers reservation quarantine, capacity release at key expiry,
material clearing, restart persistence and fresh one-time grants. The separate
SAE HTTPS scenario confirms valid matched retrieval before expiry, HTTP 401 and
cleared material after grant expiry, HTTP 503 from expired-only inventory, and
fresh matched delivery after generation resumes. It uses the dedicated short-TTL
A–B project, not the live relay pools. The sixteen-check combination that additionally
includes direct-delivery recovery has not yet been reported as run. The latest
combined run also passed delayed B–C forwarding after key expiry: HTTP 503
without an SAE key, confirmed late-hop rejection, no grants, consumed upstream
copies, expired/cleared destination material, and fresh delivery after restoring B.
Normal RPC timeouts may precede the late-hop rejection; expiry was verified by
separate metadata/marker audits, not inferred from 503 alone.
Clock skew and long-duration expiry under saturation remain unvalidated.

A controller stop/start test during bounded chat traffic passed separately in the
operator's Docker run: one of eight active messages was acknowledged and observed,
seven failed without retries, and an offline allocation probe was rejected.
The manager acquired a new boot identity while node boots stayed unchanged; link
policies were restored, generation resumed or obeyed pool limits, and fresh chat
worked in both directions. It is optional via `--include-controller-restart` and
is included in the current sixteen-check baseline. This is graceful stop/start, not a
deterministic manager crash at a transaction boundary.

A live AB loss/noise change test passed separately in the operator's Docker run.
Both endpoints agreed on each version; moderate loss reduced detections while
producing a usable key, and high noise/complete loss aborted without KMA ingestion.
Original parameters were restored, generation and fresh delivery recovered, and
12/12 chat messages were acknowledged and observed using buffered supply as needed.
It is included in the current baseline, optional via `--include-channel-update`.
The combination adding channel changes and configuration recovery passed in the
fifteen-check run; direct recovery was not selected.

The post-activation configuration-interruption scenario passed separately in the
operator's Docker run: B restarted with its durable pending proposal, QKD remained
gated without new sessions, reconciliation completed the original version, and
policy restoration and fresh generation/relay succeeded. It is optional via
`--include-config-recovery`, included in the current baseline. Adding channel
updates and configuration recovery gives fifteen checks without direct recovery;
the combined fifteen-check run passed. Including direct recovery gives sixteen;
that larger combination is unverified.

A four-node alternate-route Docker deployment/test is implemented, using new
allocations on A–D–C while B is offline and returning to A–B–C after recovery.
The operator's Docker run passed preferred-route delivery, alternate-route
delivery while B was offline, and preferred-route recovery, including exact pad
consumption and one-time retrieval. It remains outside the fifteen-check baseline.
It does not migrate or retry uncertain transactions.

An eight-node, twelve-link deployment is prepared in `dist/qkdn-mesh8`, using
`distributed_qkdn/config/mesh8_example.json`. Its standalone test checks four-hop
A–B–D–F–H delivery, A–C–E–G–H delivery while B is offline, and restoration of the
preferred route. The operator's Docker run passed on 12 November 2026: all eight
nodes negotiated authenticated PQC TLS, all twelve links supplied paired keys,
and both routes passed matching-key, exact pad-use, intermediate-isolation and
one-time-grant checks. Preferred routing recovered after B restarted. This
check is available in regression via `--include-mesh`. The combined sixteen-check
selection stopped at inventory recovery with `inventory_recovery_timeout` in the
operator's run `20261112T151547Z-d086ebb6`, before reaching mesh. A subsequent fix
allows exact-ID peer-quarantine propagation while generation holds its round lock;
full inventory scans remain gated. Targeted local tests pass, including a busy-lock
case. The operator's subsequent standalone Docker inventory-recovery run passed:
the asymmetric A copy was quarantined, the healthy paired control stayed available,
and fresh relay delivery worked while quarantined copies remained unavailable.
The combined sixteen-check rerun subsequently passed at
`dist/regression/20261112T153602Z-efa91668/summary.json`, establishing the latest
baseline including mesh. See
[the topology guide](distributed_mesh.md) for startup commands and layout.

- **Research security model:** BB84 reconstruction workers are trusted simulation
  components. Preparation descriptors are not quantum transmission and are not
  secret from a server administrator. Entropy accounting is heuristic, without
  a composable finite-key security proof. Relay nodes are explicitly trusted.
- **ETSI profile:** status and GET/POST key delivery support byte-aligned 128–4,096-bit outputs
  and bounded batches (up to 16). The 13 November update adds stricter extension
  and UUID validation, retrieval extension objects and standard-aligned 400/401
  distinctions. Local checks pass; Docker verification of this update is pending,
  so the sixteen-check baseline predates it. No independent conformance
  certification is claimed. Variable-size direct/relay local tests include the
  maximum 16-by-4,096-bit batch; the operator reported all variable-size tests passed.
  A subsequent conservation update retains reusable tails, combines blocks and
  fragments, and consumes exact relay pad lengths. Local conservation, restart
  and rollback tests pass; the operator subsequently reported all split/combine
  tests passed. The operator's staged mesh stress run completed with workload
  failures: 335/500, 308/1,000 and 418/2,000 matched at concurrency 4/8/16.
  All reported failures were `relay_no_paired_route`; observed delivery rates
  were 2.719/2.154/1.787 per second. Report: `dist/mesh-stress-01/summary.json`.
  This is overload characterization, not a replacement for the regression baseline.
  Multicast is explicitly advertised as unsupported;
  unknown mandatory extensions are rejected. See [API profile](distributed_etsi014.md).
- **Recovery availability:** uncertainty is resolved by conservative retirement,
  not by restoring keys. Lost SAE/worker responses can lose usable application
  keys. A source response lost after a completed relay can leave a destination
  grant until expiry; completed controller plans are not automatically uncertain.
- **Distributed atomicity:** endpoint commits are not one global atomic transaction.
  Metadata recovery does not establish exactly-once message delivery or physical
  secure deletion. Uncertain records still occupy capacity until expiry.
- **Storage and lifecycle operations:** SQLite contains plaintext simulation secrets.
  No encrypted-at-rest store, secure-erasure guarantee, automated backup/restore,
  certificate renewal/rotation/revocation workflow, or journal compaction is provided.
- **Availability and deployment:** one controller, no controller failover. Docker
  validation uses one VM/kernel; separate-host routing, firewalls, clock skew,
  WAN deadlines and physical power/disk failures remain unvalidated. Expiry assumes
  reasonably synchronized clocks. No automatic SSH/environment/firewall provisioning.
- **Monitoring:** history and counters reset on restart. No long-term metrics backend,
  alert delivery or dedicated recovery-event history. The dashboard is read-only
  local HTTP, published only on the VM loopback interface in the supplied Compose.
- **Chat and scaling:** console UI, VM-local Docker adapter, serialized per-SAE
  worker requests and bounded controller admission. No production remote SAE worker
  service, durable message queue, transparent retries or exactly-once chat delivery.
  Higher concurrency and long-duration saturation still need characterization.

## Operator references

- [Core runtime and controls](../distributed_qkdn/README.md)
- [Docker deployment and recovery tests](../distributed_qkdn/deployment/docker/README.md)
- [Distributed chat and latency definitions](distributed_chat.md)
- [Full regression suite and report format](distributed_regression.md)
- [Command collection](../distribute_command.txt)

Recommended next work: keep the regression suite as the baseline, add longer-run
resource/expiry and higher-concurrency characterization, and choose the next
product feature separately from claims of security or production readiness.
