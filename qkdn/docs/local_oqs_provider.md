# Local pinned oqs-provider

This installation uses no Docker and makes no changes to conda `netSquid` or the system HAProxy service.

| Component | Local version |
| --- | --- |
| HAProxy | `/usr/sbin/haproxy`, 3.2.9-1ubuntu2.2 |
| OpenSSL used by HAProxy and this build | System OpenSSL 3.5.5 |
| liboqs | User-supplied 0.16.0 source |
| oqs-provider | `dfefe2db4bca998e497bbaa132340b4a5d50e80e` (reports 0.12.0-dev) |

The reference runbook specifies HAProxy 3.2.6. This installation does not establish reproduction of its 4568.4 TPS result. With OpenSSL >=3.5, this provider disables its algorithms that OpenSSL supplies natively, including ML-KEM and ML-DSA. Those algorithms therefore use the default provider on this machine.

## Build

Run from the repository root. Sources are `liboqs-0.16.0/` and `oqs-provider-dfefe2d/`. The latter was obtained with:

```bash
git clone https://github.com/open-quantum-safe/oqs-provider.git oqs-provider-dfefe2d
git -C oqs-provider-dfefe2d checkout --detach dfefe2db4bca998e497bbaa132340b4a5d50e80e
```

Matching development headers were downloaded and extracted locally; no system package was installed:

```bash
mkdir -p .pqc-build/debs .pqc-build/openssl-dev
(cd .pqc-build/debs && apt-get download libssl-dev=3.5.5-1ubuntu3.7)
dpkg-deb -x .pqc-build/debs/libssl-dev_3.5.5-1ubuntu3.7_amd64.deb .pqc-build/openssl-dev
bash scripts/build_local_oqs_provider.sh
```

The script is specific to this machine's x86-64 system library paths and extracted headers. It installs into `.pqc-local/` and builds tests and speed executables under `.pqc-build/liboqs/tests/`. The configuration contains absolute paths; rebuild it if the project moves. Use headers matching the runtime if the system OpenSSL version changes.

## Use explicitly for a process

From the repository root:

```bash
OPENSSL_CONF="$PWD/.pqc-local/openssl-oqs.cnf" /usr/bin/openssl list -providers
OPENSSL_CONF="$PWD/.pqc-local/openssl-oqs.cnf" /usr/sbin/haproxy -vv
OPENSSL_CONF="$PWD/.pqc-local/openssl-oqs.cnf" /usr/bin/openssl list -kem-algorithms -propquery 'provider=oqsprovider'
```

Do not replace `qkdn_simulator/gateway/openssl.cnf` with this provider-loading configuration: the simulator configuration also enforces its TLS algorithms. This file only enables the default and OQS providers; it does not enforce a TLS policy or change an already-running process. No system service was restarted.

## Validation on this machine

- Both default and oqsprovider are active in `/usr/bin/openssl`.
- HAProxy `-vv` reports `OpenSSL providers loaded : default oqsprovider` with the opt-in config.
- `ldd` resolves the provider to `.pqc-local/lib/liboqs.so.9` and system `libcrypto.so.3`, with no missing dependencies.
- liboqs `test_kem ML-KEM-768` and `test_sig ML-DSA-65` passed.
- All 10 upstream oqs-provider CTest suites passed (9.12 seconds), including KEMs, signatures, TLS groups/signatures, encoding, and algorithm overlap.
- Algorithm listings confirm `ML-KEM-768` and `ML-DSA-65` belong to `default`; `frodo640aes` and `falcon512` belong to `oqsprovider`.

Repeat the cryptographic checks:

```bash
.pqc-build/liboqs/tests/test_kem ML-KEM-768
.pqc-build/liboqs/tests/test_sig ML-DSA-65
ctest --test-dir .pqc-build/oqs-provider --output-on-failure --timeout 180 -j 2
```

Build and test logs are `.pqc-build/provider-install.log` and `.pqc-build/provider-tests.log`. These correctness checks are not a throughput benchmark.

For the implemented simulator-to-simulator socket path through one shared HAProxy, see [shared-proxy socket transport](shared_proxy_sockets.md). That mode uses end-to-end native PQC TLS through the proxy and does not need the provider-loading configuration in this document.
