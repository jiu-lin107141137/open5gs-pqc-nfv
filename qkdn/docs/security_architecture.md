# Security architecture and integration gate

M1 is a local simulation with predictable PRNG bytes, ordinary process memory and no network listeners. It is not safe key distribution. The logical trusted-node boundary has no OS isolation in a shared process. KSA/application responsibility demarcation follows Y.3803 §7.4; module cryptographic boundaries remain conceptual. See [architecture sources](architecture.md).

Project transport target (not an ITU-mandated cipher suite): TLS 1.3, X25519MLKEM768 key establishment, ML-DSA-65 certificate authentication, mutual authentication wherever endpoint identity is required. Never infer PQ authentication from hybrid key exchange. No insecure fallback adapter exists. Historical M0 status: M3 integration was blocked/unverified pending a gateway runbook, certificates and handshake evidence. See the M3 update below for current results. The initial runbook search found no matching file in the repository, parent project tree (depth 4) or home tree (depth 4). System OpenSSL reports 3.5.7; that alone proves no handshake or interoperability. The netSquid Python ssl module also reports OpenSSL 3.5.7; no handshake was attempted.

Design: one or a few shared HAProxy processes with distinct logical identities and protected backend paths. A localhost plaintext backend cannot automatically preserve the intended security boundary. Acceptance requires negotiated TLS version/group, certificate public/signature algorithms and chain verification in both directions, peer-to-node binding, rejection of classical-only/mismatched/unauthorized peers, and no key leakage in logs. Collect both client and server handshake evidence before enabling a secure adapter. TLS resource costs and QKD OTP/authentication costs must be measured separately.

ETSI GS QKD 014 API names/payloads remain unverified and unimplemented. Before M5 fetch the official ETSI specification and validate status, request and retrieval schemas; map HTTPS to KSA, never private KMA storage. Security methods and implementation choices must not be attributed to Y.3803 as normative algorithms.

## M2 update

Protocol-mode post-processing uses deterministic simulation-only HMAC fixtures with tamper/replay tests. This is not secure transport or authenticated KMA synchronization. The privacy budget has no finite-key proof. Actual TCP and PQC integration remain deferred/blocked pending M3 evidence. See [protocol mode](protocol_mode.md).

## Local observability addition

A loopback-only, read-only HTTP dashboard now serves aggregate metrics and static assets. Earlier statements about no listeners apply to the core simulator, not this optional launcher. This is not a protected QKDN classical reference point and does not provide TLS, authentication, key supply or key export. See [dashboard boundaries](dashboard.md).

## M3 update

The user supplied the gateway runbook and benchmark ZIP; both have been reviewed in [pqc_reference_review.md](pqc_reference_review.md). Native mutual PQC TLS is now implemented and verified on netSquid. The older statement that no handshake was attempted describes the earlier milestone only. Actual Kq-1 and module protocol exchanges now have an opt-in protected transport; the explicit fixture mode remains for local research tests. Gateway-stack reproduction remains blocked because Docker/HAProxy/oqs-provider are absent. See [transport implementation and limits](pqc_transport.md).
