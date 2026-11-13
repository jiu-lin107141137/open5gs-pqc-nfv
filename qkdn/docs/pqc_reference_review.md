# Supplied PQC references: review and reconciliation

Read both user-supplied references, including every README/script in the ZIP, without executing bundled scripts. Their operational instructions are reference material, not authorization to remove containers or change a shared deployment.

- `/home/chun-hsiang-wang/Downloads/pqc_gateway_runbook.md`; SHA-256 `2a4c7d6bf799f85418ead5e62fd420ce62ad55f724967570670c5d9a186409ec`.
- `/home/chun-hsiang-wang/Downloads/pqc-algo-bench.zip`; SHA-256 `9a35457812320cdcae03e0a2d597732b480bdfcf00655439ce51c54fc5aef3a3`.

## Runbook alignment

The runbook describes HAProxy 3.2.6, liboqs 0.16.0 and oqs-provider commit dfefe2d on dsldual3090. Its cited 4568.4 TPS is a baseline for that stack and methodology; it is NOT a measurement of this simulator. No crypto package, provider or interpreter was upgraded, and no shared container was removed or restarted.

This host has native OpenSSL 3.5.7 in netSquid, with its default provider. Docker, Podman and HAProxy executables were not found. Thus the referenced HAProxy/provider deployment, syntax validation and TPS reproduction are BLOCKED here. We instead verified the explicitly supported native asyncio/OpenSSL endpoint path. This is a different deployment, not a reproduction or automatic fallback to the runbook stack. Target cryptography is unchanged: X25519MLKEM768 and mutual ML-DSA-65 authentication.

The runbook's default ECDSA P-256 certificate is incompatible with the project's PQ-authentication target. New disposable test identities and their root all use ML-DSA-65, with validity/chain verification enforced by OpenSSL and peer identity bound by an allowlisted certificate fingerprint. The native test PKI has two-day validity, not the runbook container's one-day regenerated certificate. Private keys are restricted temporary test files; no production secret-management or HSM claim is made.

Runbook sections 1 and 4 require actual negotiated-group checks and isolated validation. The native tests inspect both peers' ServerHello and CertificateVerify messages and independently use openssl s_client with hostname/chain verification. Classical-only groups, classical-only signatures, missing client certificates, unregistered identities and spoofed node identities are rejected. Tests use separate ephemeral loopback ports and temporary PKI. Runtime checks discard raw handshake bytes; no session key log is enabled.

## Gateway configuration corrections

The [HAProxy 3.2 configuration manual](https://docs.haproxy.org/3.2/configuration.html) specifies certificate-file-first crt-list entries, e.g. `/root/certs/teamA.pem teamA.internal.example`. The runbook example reverses those fields. Also, its container mount places the list under `/root/certs/certs.list`, while the example bind refers to `/root/certs.list`; those paths must agree.

For a TLS-terminating bind, inspect SNI with `ssl_fc_sni`; `req.ssl_sni` inspects the raw ClientHello and belongs to passthrough inspection. The runbook's termination example also forwards plaintext and does not require client certificates, so it cannot be used unchanged as this simulator's protected classical transport. These corrections are recorded here without modifying the user's source document. See the same [official configuration reference](https://docs.haproxy.org/3.2/configuration.html).

An optional `gateway/haproxy_passthrough.cfg` preserves end-to-end mutual TLS through a shared TCP proxy. It needs no TLS termination, certificate list or provider inside HAProxy; the native endpoints enforce policy. It has NOT been executed or syntax-checked here because HAProxy is absent. The runbook's terminating-gateway design would additionally require authenticated backend transport and preservation of node identity; it is not implemented.

## Benchmark archive

The archive contains README.md and five shell scripts: list_algorithms, bench_kem, bench_sig, compare_all, negotiate_test. It contains no gateway image, source, certificates or speed binaries. The scripts expect Docker, an existing haproxy-poc-nodaemon container and `/build/liboqs/build/tests/speed_kem` / `speed_sig`. None is available here, so the scripts were inspected but not executed.

The negotiation script checks only the negotiated group and is not evidence of certificate validation or PQ authentication. compare_all reports means; raw output is needed for variance analysis, and mean/stdev alone does not measure p99. No algorithm change was requested, and research performance experiments remain Milestone 6. Do not compare our smoke timing to the runbook's TPS or infer interoperability between the native provider and oqs-provider without testing both deployments.
