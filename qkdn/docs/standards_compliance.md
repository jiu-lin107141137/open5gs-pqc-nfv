# Standards traceability

No conformance claim. Source editions and hashes: [architecture](architecture.md). Normative means mandatory source wording; recommended/optional is not elevated to mandatory. Architectural descriptions and procedural summaries are distinguished from project choices and simulation assumptions. Tests establish local behavior only.

| Standard | Clause | Requirement | Component | Test | Status |
|---|---|---|---|---|---|
| Y.3800 | 8–9 | Layering and boundaries (architecture) | core/node; separated KM roles | test_roles | Structural alignment; security unverified |
| Y.3801 | 7 Req_Q.1–3 | Secure protocol/module boundary (normative) | abstract engine | none | Not satisfied; simulation assumption |
| Y.3801 | 7 Req_Q.4; 8 Req_KM 2 | Acquisition and secure storage (normative) | KMA buffered fixture | test_matching | Partial simulation; interface/security deferred |
| Y.3801 | 8 Req_KM 1,3,4 | Engine interoperability, formatting, status (recommended) | engine protocol; KM control | test_roles | Partial; resizing deferred |
| Y.3801 | 8 Req_KM 5,10,11; 9–10 | Reporting, supply, lifecycle, control/management (normative/conditional) | KM/KSA; controller/manager roles | test_roles | Procedures deferred |
| Y.3802 | 7.2–7.4 | Functional separation (architecture) | KeyManager; role declarations | test_roles | Implemented structure only |
| Y.3802 Amd.1 | 8; Figure 1 | Reference points including Mx (architecture) | reference_points.md | manual source review | Documented; TCP deferred |
| Y.3803 | 7.1–7.4 | Agents, links and demarcation (architecture) | separate KMA/KSA/control | test_roles | Structure only |
| Y.3803 | 8.1 | Paired generation (procedure) | AbstractQKDEngine | test_matching | Simulated; no QKD security proof |
| Y.3803 | 8.2.1 | Acquire, authenticate, synchronize, store (procedure) | buffered KMA records | test_matching | Partial; no authenticated promotion |
| Y.3803 | 8.2.2–8.2.6 | Requests, relay, supply, reroute, lifecycle (procedures) | future KMA/KSA/control | none | Deferred |
| Y.3803 | 9 | Alternative relay schemes (optional) | future relay strategies | none | Deferred |
| Y.3803 | 10 Table 1 | Mandatory identifiers; optional metadata | distinct key models | test_matching | Partial in-memory schema; wire format deferred |
| Y.3803 Amd.1 | Figure 2; 8.2.3 | Mx and relay correction | architecture documentation | manual source review | Reviewed; relay deferred |
| Project | Runtime | Python 3.10; bounded real-time asyncio | SimulationController | test_runtime; test_pool | Implemented/test results in validation.md |
| Project | Security/API | PQC TLS and ETSI API | future adapters | none | Blocked/unverified |

Unverified: all cryptographic protections, physical trust, interoperability, authenticated peer synchronization, replay/crash recovery, key erasure, complete lifecycle policies, protocol fidelity, actual TCP reference points, PQC handshake/certificate behavior, ETSI schemas and operational FCAPS. No requested ITU source was unavailable.

## Milestone 2 traceability update

| Standard | Clause | Requirement | Component | Test | Status |
|---|---|---|---|---|---|
| Y.3802 Amd.1 | 7.1; 8.1 Qdist | Distillation stages (architecture) | ProtocolQKDEngine | test_protocol_output_and_reproducibility; test_syndrome_corrects_each_single_error; test_toeplitz_matches_matrix | Simulated; actual reference-point transport deferred |
| Y.3803 | 8.1 | Paired QKD-key generation (procedure) | ProtocolQKDEngine; QKDLink | test_mixed_runtime_and_fail_closed_storage | Simulated paired output; not IT-secure QKD |
| Project | M2 authentication | Fail closed on modified/replayed post-processing messages | TranscriptEndpoint | test_tampering_aborts_at_every_stage; test_authentication_binding_and_replay; test_previous_batch_replay_aborts | Fixture checks pass; deterministic public PSK is not secure authentication |
| Project | M2 estimation/verification | Abort without a key on rejected batches | ProtocolQKDEngine | test_abort_paths | Implemented simulation choice |
| Project | M2 execution | Interchangeable modes; raw-rate pacing | QKDEngine; QKDLink | test_protocol_period_uses_raw_rate; test_mixed_runtime_and_fail_closed_storage | Implemented |

Protocol stages are now tested locally, but physical fidelity and cryptographic security remain unverified. The formula, syndrome code, hash, authentication algorithm, thresholds and frame format are project choices, not normative ITU requirements. The prior M1 rows are historical baseline statuses; this section updates only M2-related behavior. ETSI, PQC/TCP, KMA peer authentication, relay, lifecycle and FCAPS remain unchanged/deferred.

## Milestone 3 update

| Standard | Clause | Requirement | Component | Test | Status |
|---|---|---|---|---|---|
| Y.3802 Amd.1 | 8.1–8.2 | Logical reference points (architecture) | TCPRuntime Qsync/Qdist/Kq-1 adapters | test_pqc_integration | Protected TCP delivery implemented; project wire protocol |
| Y.3803 | 8.2.1 | KMA acquisition/authentication (procedure) | Kq-1 ingress | test_pqc_integration | Protected candidate acquisition only; peer key synchronization still deferred |
| Project | M3 TLS | Hybrid TLS plus mutual PQ authentication | TLSIdentity | test_pqc_integration; independent openssl s_client | Verified native Python/OpenSSL; not an ITU-mandated cipher suite |
| Project | M3 RPC | Bounded frames, ACKs, reconnect, replay protection | RPCClient/RPCServer | test_transport; pqc_scenario | Verified in-memory lifetime; crash recovery deferred |
| Project | Supplied runbook | HAProxy/liboqs/oqs-provider deployment | Optional passthrough template and reference review | Not run | BLOCKED: tooling/stack unavailable |

TLS proof does not prove IT-secure QKD, authenticated KMA peer key identity, secure storage, relay or authorized supply. Those requirements remain unverified/deferred. Certificate/group inspection and mutual-authentication tests are actual executions, not inferred from algorithm listings.
