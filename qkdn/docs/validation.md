# Actual validation results

2026-10-17, existing conda environment `netSquid`.

- Executable: `/home/chun-hsiang-wang/anaconda3/envs/netSquid/bin/python`
- Python: 3.10.20; pytest: 9.1.1; Python SSL: OpenSSL 3.5.7.
- Final `python -m pytest -q`: **22 passed in 0.73s**.
- `python -m qkdn_simulator.experiments.basic`: five nodes, four links, seven generated/delivered blocks per link, 0.504333 seconds elapsed, zero pool drops. Maximum observed generation wake-up lateness approximately 2.30 ms. This is a smoke run, not a performance guarantee or M6 experiment.
- Initial run: 11 passed and nine async tests could not execute because pytest-asyncio was absent. Tests now use asyncio.run; no packages or interpreters were installed or upgraded. An intermediate run passed 20 tests before two additional validation cases.

Coverage: matching bytes/IDs, buffering without false authentication, immutable records, separate roles, multi-link topology and isolated nodes, reproducible engines, elapsed-time pacing, delay/availability, concurrent capacity admission, duplicate/conflict handling, local deletion, asymmetric saturation, blocked consumers, cancellation, context cleanup, worker failure, and invalid configurations.

No protocol-mode, actual TCP, PQC TLS, ETSI API, key relay, authenticated synchronization, secure erasure, control/FCAPS integration or cross-platform test was run. These capabilities remain deferred/unverified as documented in standards_compliance.md. No compliance claim follows from these tests.

## Milestone 2 validation

Existing netSquid Python 3.10.20; no environment changes.

- Final `python -m pytest -q`: **54 passed in 1.19s** (22 core cases plus 32 protocol cases).
- `python -m qkdn_simulator.experiments.protocol`: 10 attempted/generated/delivered 256-bit blocks, 2560 buffered bits at each endpoint, zero aborts/drops, elapsed 0.501613 seconds. Last batch corrected one bit; maximum observed wake-up lateness about 1.63 ms. This is a local smoke example, not a security or performance guarantee.
- Protocol tests include exhaustive seven-bit single-error correction, independent Toeplitz matrix comparison, seeded reproducibility, stage-level tampering, wrong key/context/order, replay across batches, excess QBER, insufficient data/budget, failed verification, mixed-mode runtime and raw-bit pacing.

No real TCP/PQC, physical BB84 device validation, composable security proof or authenticated KMA storage was tested. Deterministic authentication keys remain simulation fixtures. Milestone 3 has not been started.

## Local dashboard validation

- Existing netSquid environment: **56 tests passed in 1.86s**.
- HTTP tests cover static routes, live snapshot updates, aggregate-only serialization, deferred statuses, forbidden Host/Origin, rejected mutation methods, path traversal rejection, and cleanup of connected clients.
- Running localhost smoke check: HTTP 200, five nodes/five links, running status; stored candidate totals increased from 580 to 618 across two snapshots.
- Node.js is absent. Installed GJS/SpiderMonkey successfully parsed the dashboard JavaScript with `new Function`; no runtime dependencies were installed.
- Milestone 3 remains on hold. This dashboard is observability only.

- Final regression rerun: **56 passed in 1.85s**. Firefox rendered the static layout and produced `docs/dashboard-preview.png`; the capture occurred in the initial connecting state. Live browser interactions remain unverified because the isolated automation endpoint did not start. HTTP data updates and JavaScript syntax were verified independently.

## Milestone 3 validation — native transport

Environment unchanged: netSquid Python 3.10.20, native OpenSSL 3.5.7 default provider. Both user-supplied PQC references were inspected; provenance and differences are recorded in pqc_reference_review.md.

- Final full suite: **64 passed in 4.92s**.
- The integration scenario additionally exercised eight negative security cases, bounded admission, uncertain-outcome timeouts, ACK-loss replay, reconnect, and eight shutdown timings. It executed actual TLS connections, not mocks.
- Mutual peer evidence: TLSv1.3, X25519MLKEM768 group, ML-DSA-65 CertificateVerify in both directions and TLS_AES_256_GCM_SHA384 record cipher. Certificate public-key and certificate-signature algorithms are also checked.
- Independent openssl s_client verified the peer chain/hostname and reported `Signature type: mldsa65` and the required hybrid group. Public evidence is saved in [pqc_validation.json](pqc_validation.json).
- Mixed three-node/two-link smoke: three reused verified client connections; 28 Kq-1 acquisitions, 56 Qdist exchanges, seven Qsync notifications and three Kq-2 probes in 0.502874 seconds. Both engines delivered seven blocks per link; no pool drops. Counts are smoke-run observations, not performance guarantees.
- Separate PQC dashboard smoke on port 18765: running, five nodes and five verified connections. The temporary dashboard exited with status 0 after SIGTERM. The previously launched fixture dashboard was not migrated or replaced. Updated JavaScript parsed successfully using GJS.
- Testing caught unsupported classical curve naming (`X25519` in this Python API), the CLI's `mldsa65` label, and an intermittent shutdown race around await completion/cancellation. Tests were corrected and runtime shutdown now uses cooperative stop signals plus stream shutdown before joining workers. Repeated shutdown checks and a subsequent evidence run passed.

No global configuration, interpreter, Docker deployment or provider version was changed. The original benchmark scripts were not executed: Docker/HAProxy/oqs-provider and the referenced speed binaries are unavailable. HAProxy passthrough configuration is supplied but has not been syntax-checked or deployed here. No comparison to the runbook's 4568.4 TPS is valid. Native-to-oqs-provider interoperability remains unverified.

Protected acquisition does not promote KMA candidates to authenticated peer-synchronized keys. Relay, supply, distributed crash recovery and ETSI procedures remain Milestone 4/5 work. Milestone 4 has not started.

## Controlled SAE workloads and independent chat — 2026-10-21

The sections above record earlier milestones; their deferred-feature statements describe those earlier runs.

- Full regression in the existing `netSquid` environment: **78 passed in 20.32s**. The command included `PYTHONPATH="$PWD/.chat-deps:$PWD"` to exercise the optional chat dependency. Local socket integration tests required execution outside the filesystem/network sandbox; the restricted run could not create listeners.
- Local SAE workers support independent target rates and pause/resume. Tests cover pacing and actual WebSocket control, plus seven-node generation, delivery and trusted relay. Worker starts are staggered to reduce synchronized contention; targets remain offered demand rather than guaranteed throughput.
- Alice and Bob ran in separate OS processes, exchanging messages in both directions over authenticated PQC TLS sockets. Each obtained matching keys through ETSI 014, shared HAProxy and trusted relay. Tests cover authenticated-encryption tampering, ciphertext replay rejection and external SAE request counters.
- The real dashboard launcher exported separate restricted client bundles into a new nested session directory and shut down cleanly. Bundle contents and private-key permissions are checked.
- GJS parsed the updated dashboard JavaScript successfully. Tcl 8.6.15 is available. Desktop hover rendering and actual communication across VMs remain unverified.
- `cryptography==46.0.3` and its dependencies are installed only in the workspace `.chat-deps` directory; the conda environment was not modified.

Run instructions: [controlled SAE workloads and independent chat parties](sae_chat.md). These tests do not establish production security, durable recovery, formal standards compliance or a performance benchmark.

## Background key synchronization fix — 2026-10-21

- Full regression: **79 passed in 24.50s**, using netSquid and the workspace chat dependency with local networking allowed.
- Key-delivery runtime now owns background synchronization workers, independent of SAE consumption. Shutdown cancels and joins those workers before closing transport clients.
- Confirmation passes are bounded to 32 candidates and rotate past unmatched candidates. A 1,024-block full-pool regression verifies bounded work and progress past an unmatched prefix. This avoids unbounded socket round trips inside an allocation deadline; it does not reset poisoned RPC sessions or recycle uncertain reservations.
- The separate-process chat integration now waits for at least two ready keys in every link pool before any SAE request, then verifies bidirectional delivery. No local simulated SAE workload is needed to synchronize keys.
- Dashboard link rows expose buffered/reserved counts and transport telemetry exposes worker status/errors. Updated JavaScript parsed successfully in GJS; visual rendering was not tested.
- An existing running simulator must be restarted, and chat clients must use bundles from the new session. The reported live instance was not inspected or restarted by this validation.

## Local SAE pause controls — 2026-10-21

- Rate changes and pause commands are now independent: applying a rate no longer resends a potentially stale pause state. Added atomic pause/resume for all local rows through the existing control WebSocket.
- Controls show pending/confirmed/failure feedback and prevent overlapping UI commands. Table refresh is deferred during a control request or active pointer interaction. The historical throughput column is explicitly labeled lifetime average.
- The seven-node integration test pauses every row, waits for in-flight operations to finish, edits a rate while paused, and verifies unchanged SAE request/success/key counters before resuming. WebSocket tests cover partial commands and pause-all.
- Extended execution exposed intermittent shutdown timeouts; workload and background synchronization loops now also observe cooperative stop flags.
- The user's running browser session was not inspected; the stale-state control flaw was identified from code. Visual browser interaction remains unverified.
- Final full regression after these changes: **79 passed in 31.39s** in netSquid with workspace chat dependencies and local networking allowed. Dashboard JavaScript syntax also passed GJS parsing.

## Relay-path display and resource experiments — 2026-10-21

- Full netSquid regression: **80 passed in 30.32s**. After extending the actual WebSocket test to exercise link-limit/reset commands, that test separately passed in **0.60s**.
- New rerouting regression selects A–B–D, depletes AB, verifies A–C–D, depletes AC and checks explicit no-route telemetry, then restores admission and generates fresh keys to recover A–B–D.
- Limit controls atomically retire excess unreserved copies at both endpoints and impose a persistent admission bound. Tests cover rejection during reservations, invalid limits, blocked refill at zero, and restoration without resurrecting deleted material.
- Topology highlighting reflects the latest selected route; a failed route search clears the old selection. Link-specific limits are visible in the node inspector. JavaScript syntax passed GJS parsing; browser visual behavior was not verified.
- These controls are local simulator fault/resource injection, not ETSI 014 operations. The existing SAE HTTPS API and normal protected KME socket protocols remain unchanged.

## Request-driven relay default — 2026-10-21

The synthetic Alice–Bob SAE requester now starts paused. The relay implementation remains invoked by SAE `enc_keys` requests only; background synchronization and resource-limit controls do not initiate relay. Explicitly resuming that row (including resume-all) enables simulated SAE requests.

The seven-node integration regression passed in **10.82s**. It verifies zero relay attempts/sessions while background generation, synchronization and adjacent SAE traffic run, then verifies successful relay after explicitly enabling the simulated requester.

## Relay failure notification and event log — 2026-10-21

- Full regression: **81 passed in 30.39s**. JavaScript syntax passed GJS parsing; graphical rendering was not verified.
- Relay records bounded, metadata-only failure events for discovery, preparation and forwarding outcomes, including requester, recipient, timestamp and attempted route. Raw exceptions and key-bearing payloads are excluded.
- Chat maps known KME failure messages to explicit sanitized user notifications, with generic fallback for unknown/untrusted text. Tests cover no-route events, uncertain forwarding events and sanitization.
- Dashboard shows newest failures first, retaining up to 100 per source KME for the session. Events are not persisted across restart.
- An older integration assertion depended on relay winning reservations against simultaneous direct requests. The test now isolates the relay requester after verifying pause behavior; it does not assert scheduling fairness under contention.

## Visible chat failure notifications — 2026-10-22

- Chat failures now create persistent red entries in the bounded in-memory chat view, update status and request a desktop bell. They are no longer status-only text that the next operation hides.
- A sender receiving a KME error emits a local notification and sends a fixed-code failure notice over the already authenticated peer socket. The receiver acknowledges and emits its own notification without requesting another key. An unacknowledged notice is reported to the sender; delivery cannot be guaranteed to a disconnected peer.
- Chat tests: **4 passed in 11.49s**. Integration depletes all Alice exit links, sends an actual ETSI request, checks a no-route failure notification at the sender and an explicit failure notification at the peer over real PQC sockets, and checks the dashboard relay event. No plaintext is delivered. Python compilation also passed.
- Actual desktop rendering and audible bell were not visually/audibly verified. Restart both chat clients to load this code.

## Aging pools and relay availability — 2026-10-24

- Reproduced a preparation failure with 32 locally available keys whose peer copies were reserved by earlier uncertain work, followed by fresh usable keys. Previous inventory repeatedly selected the stale prefix. The new regression succeeds without releasing or consuming those uncertain reservations.
- Direct allocation and relay inventory now check both endpoint copies over authenticated sockets in bounded batches and prefer fresher matching keys. This reduces, but cannot eliminate, expiry/reservation races after selection.
- Full regression: **82 passed in 41.02s**. The dashboard integration now waits for actual direct-delivery progress rather than counting certificate/transport startup time as simulated workload time.
- `tests/relay_soak.py`: **16 matching bidirectional deliveries**, **1,574 expired records**, clean shutdown, using an 8-second key TTL and a 10-second idle gap. An earlier stress run with a 2-second TTL failed during preparation; deadlines do not guarantee completing relay within such a short TTL.
- The user's live run was not inspected. This reproduces and fixes one accumulated-state failure mode, not all possible causes of “no path selected.” Finite safety-history limits remain; no multi-hour or unlimited-runtime claim is made.

## Acquisition socket isolation — 2026-10-24

- Full netSquid regression: **83 passed in 42.62s**.
- Acquisition now has a persistent RPC client per node/link endpoint, separate from node control, in both native and shared-proxy runtimes. Sessions retain independent ordering, replay protection and fail-closed uncertainty behavior.
- Real HAProxy/PQC TLS integration deliberately blocks AB acquisition at node B while verifying BC acquisition and B's control status still complete before AB is released. Connection reuse and clean shutdown are checked.
- This verifies removal of shared-client acquisition blocking, not a sustained-throughput improvement or elimination of every backpressure cause. One asyncio event loop and growing-history scans remain. The user's running instance was not inspected or restarted.

## Stage 1 active indexes — 2026-10-24

- Full netSquid suite: **86 passed in 35.99s**.
- New scan-guard tests retain 10,000 consumed keys and prohibit iteration over historical dictionaries during synchronization, expiry, ready lookup and summaries. Both standalone and per-link stores pass. Replay rejection, expired reservation rejection, deletion accounting and bounded stale expiry queues are checked.
- Grant tests retain 10,000 delivered grants, verify pending/expired/delivered counters and expiry without historical scans, and reject reusing an existing grant ID. Existing batch-delivery integration caught an initial indexing error; it was corrected before the final full regression.
- Fixed-live-set benchmark (32 active keys, 500 sampled cycles): median combined expiry/lookup/summary/admission/deletion cost **7.23 µs** with zero consumed history, **7.41 µs** with 10,000, and **7.29 µs** with 50,000. Expiry heap entries were 47, 102 and 62 respectively. These local observations show stable cost in this microbenchmark, not a general latency guarantee.
- Real-socket expiry/idle soak: **16 matching bidirectional deliveries**, **1,404 expired records**, clean shutdown.
- Normal dashboard and key-management paths no longer call the full-history `records()` view. Historical records and replay/admission bounds remain; memory retention and eventual safety-limit exhaustion are stage 2 work. No live simulator was restarted or migrated.
