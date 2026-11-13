# Milestone 3: native PQC TLS transport

## Run in netSquid

From the repository root:

```sh
OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" \
  conda run --no-capture-output -n netSquid python -m qkdn_simulator.experiments.pqc
```

The command generates disposable ML-DSA-65 test PKI, runs a three-node mixed-mode simulation, prints aggregate metrics and public handshake evidence, then deletes the temporary PKI. It does not modify global OpenSSL configuration. OPENSSL_CONF must be set before Python loads ssl; changing it inside an already-running interpreter is insufficient. Missing/unsupported policy or a failed verification raises an error; the runtime never switches to plaintext or fixture mode.

For the dashboard, use the same environment setting with `python -m qkdn_simulator.dashboard --pqc`. Use `--port 8766` if the earlier dashboard is still running. That earlier process is not automatically migrated. The dashboard HTTP listener itself remains loopback observability, separate from the PQC transport.

For custom code, generate/load an identity directory and pass `transport=TCPRuntime(pki_directory)` to `SimulationController`. The identity manifest maps `gateway` and `node:<configured ID>` to certificate/key stems. Every node must have an approved identity; startup probes all identities before starting generation. A call without a transport retains explicitly labelled research fixture mode for reproducibility and regression testing.

## Security and topology

One Python process/event loop hosts one shared TLS listener and persistent per-node clients. A logical node certificate may originate its own module/KMA/KSA messages; routing adapters restrict destination/reference-point operations. Mutual certificate chain and expiry checks, gateway hostname validation and peer fingerprint allowlists precede application traffic. All test leaf certificates and the CA have ML-DSA-65 public keys and certificate signatures.

OpenSSL configuration permits only TLS 1.3, X25519MLKEM768 and mldsa65. Each connection additionally checks actual ServerHello key_share group 0x11ec, both CertificateVerify schemes 0x0905, TLS version, peer pin and absence of session resumption before application frames are processed. Negotiated record cipher observed: TLS_AES_256_GCM_SHA384. Python 3.10's public set_ecdh_curve API cannot select the hybrid group, so policy comes from OpenSSL initialization. CPython's private `_msg_callback` provides inspection; unavailable callbacks fail closed. This implementation is verified specifically on the installed CPython 3.10.20/OpenSSL 3.5.7 stack, not every Python/OpenSSL build.

Source references: [OpenSSL SSL_CONF_cmd](https://docs.openssl.org/3.5/man3/SSL_CONF_cmd/) and [group configuration](https://docs.openssl.org/3.5/man3/SSL_CTX_set1_curves/). The project's policy is stricter than an unrestricted default list. See [supplied-reference review](pqc_reference_review.md) for differences from the HAProxy/oqs-provider runbook.

The shared endpoint dispatcher is inside the simulator's trusted process. It can see plaintext after TLS decryption; node separation is logical, not OS/hardware isolation. Gateway dispatch invokes the destination module/agent ingress. QKD protocol calculations remain in the central simulation engine, with public exchanges delivered and ACKed through the destination module adapter. This is not an implementation of autonomous physical QKD appliances. There is no plaintext network segment between proxy and endpoints in the optional passthrough design.

## Implemented reference-point adapters

| Point | Operation | Runtime behavior |
|---|---|---|
| Kq-1 | acquire | Local node module → same-node KMA over TCP/TLS; topology, size and metadata validated; explicit stored/duplicate/full ACK |
| Qsync | batch-start | Module-pair synchronization notification over TCP/TLS before a protocol batch |
| Qdist | exchange | Bases, detections, samples, estimate, syndromes, verification and privacy seed over TCP/TLS |
| Kq-2 | status | Local-node control/status transport probe; no operational control procedure |
| Kx-1 | status | KMA endpoint reachability/status only; relay/authenticated key synchronization deferred |
| Kx-2 | status | KSA endpoint reachability/status only; key synchronization and supply deferred |

Named points are routing fields, not port numbers. Unsupported operations (including relay) fail explicitly. Ak/ETSI, Ck/Mk and other operational control/management interfaces remain deferred with their procedures. No placeholder TCP ping is claimed to implement those standards procedures.

Generated observations and module output buffering still use bounded internal queues; the module's classical handoff to KMA goes through the adapter. In TCP mode the protocol engine uses TLS authentication instead of its deterministic HMAC fixture. `auth_tag_bits=0` means no fixture HMAC tags were used, NOT zero TLS overhead. KMA candidates remain BUFFERED/unsynchronized: protected acquisition alone is not Y.3803 peer key authentication.

## Framing, retries and lifecycle

Frames are four-byte big-endian lengths plus strict JSON, capped at 262144 bytes. Duplicate JSON keys, non-finite numbers, invalid envelopes and unexpected sequence numbers are rejected. Requests carry version, session ID, sequence, request ID, source/destination, reference point, operation and payload. ACKs carry the matching ID and result/error. Error responses do not contain key material or request dumps.

Each client serializes requests and bounds admitted callers (32 by default), with deadlines and writer backpressure. After a connection failure it reconnects once and retries the identical frame. Idle server connections time out after five seconds and reconnect on the next request. Server replay state retains only the latest digest/ACK and next sequence per client session, guarded by a lock. Repeating the last identical request returns its cached ACK; conflicting or older sequences are rejected. Session count and live application clients are bounded. Initial TLS handshakes use asyncio deadlines and the OS listener backlog; this is not a network DoS-resistant acceptor.

A handler cancellation/uncertain failure poisons that session and prohibits re-execution. If a client cannot resolve the outcome after reconnect, it fails closed. The cache is in-memory and cannot give exactly-once semantics across server crashes/restarts. No relay transaction recovery, durable consumption, reconnect-after-server-restart reconciliation or distributed commit is claimed; those are later work. Requests on separate sessions still need domain-level idempotency (KMA key-ID duplicate checks).

Shutdown cancels simulation producers/consumers, closes client streams, cancels accepted RPC tasks and closes the shared listener. Metrics include mode, logical message counters, client connection count and verified server connections. No secret bytes, raw protocol payloads, handshake keys or private keys are logged.

## HAProxy option and remaining limits

The supplied [passthrough configuration](../qkdn_simulator/gateway/haproxy_passthrough.cfg) can sit on loopback port 8461 in front of native TLS port 9443, using `TCPRuntime(pki, listen_port=9443, connect_port=8461)`. Validate it with the target HAProxy build and rerun handshake/identity tests before deployment. HAProxy/container/provider interoperability is BLOCKED/unverified on this host, where those tools are absent. Native local PQC integration is verified; full reproduction of the supplied gateway environment is not.

All certificates are short-lived test material; generation refuses to overwrite an existing directory. No certificate rotation, revocation service, HSM or production PKI is provided. QKD secrecy, key lifecycle procedures and the ETSI API remain outside this milestone. No standards-compliance claim is made.

## Shared-proxy implementation update

The earlier HAProxy-absent statements above describe the original milestone environment. HAProxy is now installed locally. A separate per-node socket runtime with one managed HAProxy process is implemented and integration-tested; see [shared-proxy socket transport](shared_proxy_sockets.md). It uses TLS passthrough and adds no HTTP element-control API. The old static passthrough template is not the configuration used by this runtime.
