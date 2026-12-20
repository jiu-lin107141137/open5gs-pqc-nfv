# Quantum-Safe 5G Core: PQC and QKD Integration with Open5GS NFV

This repository implements and evaluates post-quantum cryptography (PQC) and quantum key distribution (QKD) mechanisms for Service-Based Interface (SBI) communications in a containerized 5G core based on Open5GS. The project provides a common experimental platform for comparing classical TLS, PQC-enhanced TLS, QKD-based TLS, and combined PQC–QKD TLS.

## Features

- Docker-based Network Function Virtualization (NFV) using Open5GS v2.7.6.
- TLS 1.3 with X25519MLKEM768 hybrid key establishment and ML-DSA-65 authentication.
- Distributed QKD network (QKDN) simulation with key management and ETSI GS QKD 014 key delivery.
- TLS 1.3 external pre-shared key (PSK) integration across nine SBI network functions (NFs).
- Four configurable TLS profiles with common symmetric encryption and controlled connection policies.
- Automated UE registration and PDU session experiments, resource monitoring, traffic capture, and evidence collection.

## Branches

Each branch represents an implementation or experimental development stage. Branches are not equivalent to TLS profiles: later branches support multiple profiles.

| Branch | Description | Documentation |
| --- | --- | --- |
| [`main`](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/tree/main) | Original PQC-hardened 5G core using TLS 1.3, X25519MLKEM768, ML-DSA-65 certificates, and certificate-chain and hostname verification. | [Reproduction guide](docs/REPRODUCE.md) |
| [`feature/qkdn-integration`](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/tree/feature/qkdn-integration) | Introduces the distributed QKDN simulator, including abstract and protocol-oriented QKD simulation, key management, trusted relay, PQC-protected classical transport, and key-delivery services. | [QKDN architecture](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feature/qkdn-integration/qkdn/docs/architecture.md), [regression setup](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feature/qkdn-integration/qkdn/QKDN_REGRESSION_SETUP.md) |
| [`feature/qkdn-nf-test`](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/tree/feature/qkdn-nf-test) | Integrates QKDN external PSKs into the SBI TLS handshake, extending the AMF pilot to all nine SBI NFs. Each NF has a dedicated SAE identity and KME association; supports QKD-only deployment. | [All-NF deployment](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feature/qkdn-nf-test/qkdn/docs/open5gs_all_nf_qkd.md), [QKD-only setup](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feature/qkdn-nf-test/qkdn/docs/open5gs_qkdn_only.md) |
| [`feat/tls-performance-baseline`](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/tree/feat/tls-performance-baseline) | Classical versus PQC TLS comparison using the same source code, images, TLS version, and cipher suite. Includes latency tools, UERANSIM fixes, and experiment control. Frozen baseline for the completed classical/PQC series. | [Performance baseline](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/tls-performance-baseline/docs/PERFORMANCE-BASELINE.md), [latency experiment](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/tls-performance-baseline/docs/LATENCY-EXPERIMENT-TOOL.md) |
| [`feat/qkd-performance`](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/tree/feat/qkd-performance) | Combines the QKDN NF implementation with the classical/PQC baseline. Supports all four TLS profiles, connection reuse, background key prefetching, key lifetime management, and common performance instrumentation. | [Four-profile integration](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-performance/docs/QKD-PERFORMANCE-INTEGRATION.md) |
| [`feat/vma-gate-1.2`](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/tree/feat/vma-gate-1.2) | Gate 1.2 for controlled experiments on the core VM. Provides restricted remote orchestration, image/configuration provenance, handshake verification, SBI and KM packet capture, resource monitoring, and post-run checks. | [Gate 1.2 implementation](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/vma-gate-1.2/docs/VMA-GATE-1.2-IMPLEMENTATION.md) |
| [`feat/qkd-expiry-validation`](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/tree/feat/qkd-expiry-validation) | Addresses QKD key expiry and key availability validation, including grant lifetime handling and corrected API failure counters for transport errors, non-200 responses, and invalid successful responses. The counter correction is documented as a candidate rather than a deployed fix. | [QKD integration and lifetime handling](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-expiry-validation/docs/QKD-PERFORMANCE-INTEGRATION.md), [failure counter correction](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-expiry-validation/docs/GATE12-QKD-HTTP-FAILURE-COUNT.md) |
| [`feat/qkd-4profile-deploy`](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/tree/feat/qkd-4profile-deploy) | Reproduces the isolated four-profile deployment, including image manifests, SBI network, QKDN manager and nine KMEs, test subscriber provisioning, and VM B UERANSIM setup. Includes deployment bootstrap and CPU-pinning utilities. | [Bootstrap script](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-4profile-deploy/scripts/bootstrap-qkd-perf-deployment.py), [Gate 1.2 guide](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-4profile-deploy/docs/VMA-GATE-1.2-IMPLEMENTATION.md) |

For PQC-only reproduction, start with `main`. For the frozen two-profile baseline, use `feat/tls-performance-baseline`. For the integrated four-profile deployment workflow, start with `feat/qkd-4profile-deploy` and review its prerequisites before executing administrative scripts.

## TLS Profiles

The integrated implementation selects the TLS profile through `OGS_TLS_PROFILE`.

| Profile | TLS key establishment | SBI authentication | TLS mode | Forward secrecy* |
| --- | --- | --- | --- | --- |
| `classical` | X25519 | RSA-PSS (RSA-2048 certificates) | (EC)DHE | Yes |
| `pqc` | X25519MLKEM768 | ML-DSA-65 certificates | Hybrid (EC)DHE/KEM | Yes |
| `qkd` | QKDN-derived external PSK | PSK | `psk_ke` | No |
| `pqc-qkd` | QKDN-derived PSK + X25519MLKEM768 | PSK | `psk_dhe_ke` | Yes |

All profiles use TLS 1.3 and `TLS_AES_256_GCM_SHA384`. The comparison measures complete security configurations, not the isolated cost of ML-KEM or ML-DSA.

\* Forward secrecy assumes ephemeral key material is securely erased and the relevant cryptographic mechanisms remain secure. In `qkd`, later compromise of the connection's external PSK compromises confidentiality of that recorded connection.

The two PSK profiles do not authenticate the SBI handshake using certificates. Certificates used for NF-to-KME HTTPS are separate from SBI authentication. Explicit QKD profiles require valid QKDN configuration and fail closed when usable key material is unavailable.

## System Architecture

```mermaid
flowchart LR
    subgraph RAN[VM B - UERANSIM]
        UE[UE] <--> GNB[gNB]
    end
    subgraph CORE[VM A - Containerized Open5GS]
        AMF[AMF]
        SBI[Other SBI NFs: NRF, AUSF, UDM, UDR, PCF, NSSF, BSF]
        SMF[SMF]
        UPF[UPF]
        DB[(MongoDB)]
        AMF <-->|SBI / TLS 1.3| SBI
        SBI <-->|SBI / TLS 1.3| SMF
        AMF <-->|SBI / TLS 1.3| SMF
        SMF <-->|N4| UPF
        SBI --- DB
        subgraph QKDN[Distributed QKDN simulator]
            KMEs[9 KMEs]
            MAN[QKDN Manager]
            MAN --- KMEs
        end
        AMF -.->|Key delivery| KMEs
        SBI -.->|Key delivery| KMEs
        SMF -.->|Key delivery| KMEs
    end
    GNB <-->|N2| AMF
    GNB <-->|N3| UPF
    UPF <-->|N6| DN[Data Network]
```

The diagram is conceptual and represents the later integrated experiment setup. Actual SBI paths depend on NF service discovery. The nine SBI NFs are NRF, AMF, SMF, AUSF, UDM, UDR, PCF, NSSF, and BSF. UPF is outside the SBI TLS mechanism.

In the simulated QKDN deployment, each SBI NF is associated with a Secure Application Entity (SAE) identity and a Key Management Entity (KME). The client retrieves key material through `enc_keys`; the receiving NF retrieves the corresponding material through `dec_keys` using the key identifier. The resulting external PSK is consumed during TLS establishment. The connection-reuse policy allows subsequent SBI requests to use an existing TLS connection without obtaining another key for each request.

## Repository Structure

The following represents the later integrated branches; earlier branches contain a subset.

```text
open5gs-pqc-nfv/
├── docker/                    # Build images and dependencies
├── docker-open5gs/            # Compose definitions and NF container images
├── open5gs-pqc-mldsa-src/      # Modified Open5GS source code
├── qkdn/                      # Distributed QKDN simulation and key delivery
│   ├── distributed_qkdn/      # Simulator implementation
│   ├── docs/                  # QKDN design and deployment documentation
│   └── tests/                 # QKDN regression tests
├── docs/                      # Reproduction and experiment documentation
├── scripts/                   # Build, provisioning and experiment utilities
├── tests/                     # TLS and experiment-control tests
└── validation-results/        # Recorded build/configuration evidence
```

## Getting Started

### Prerequisites

The main branch reproduction guide recommends Ubuntu 22.04 LTS (x86-64), Docker Engine with BuildKit, Docker Compose v2, Git, and Python 3. It recommends at least 4 vCPUs, 8 GB RAM, and 100 GB disk space for building the original PQC deployment. The later QKDN experiments require additional resources; the four-profile bootstrap includes optional QKDN CPU pinning on hosts with at least six logical CPUs.

Core software versions documented on `main`:

| Component | Version |
| --- | --- |
| Open5GS | 2.7.6 |
| OpenSSL | 3.5.4 |
| libcurl | 8.16.0 |
| MongoDB | 8.0 |

### Clone and Select a Branch

```bash
git clone https://github.com/jiu-lin107141137/open5gs-pqc-nfv.git
cd open5gs-pqc-nfv
git branch -r
```

Select the desired implementation, for example:

```bash
git switch main
```

Or select the integrated deployment branch:

```bash
git switch feat/qkd-4profile-deploy
```

### PQC-Hardened Deployment (`main`)

From the repository root:

```bash
sudo bash scripts/build-hardened.sh
sudo bash scripts/generate-mldsa-certs.sh
```

Follow [docs/REPRODUCE.md](docs/REPRODUCE.md) to configure environment variables, launch the layered Compose deployment, and verify the TLS handshake and certificate validation. The documented build and configuration checks do not alone establish successful fresh-VM deployment.

### Classical/PQC Performance Baseline

On `feat/tls-performance-baseline`, build the common images and generate the RSA and ML-DSA certificate sets using the branch documentation. Select the classical or PQC Compose overlay, verify the negotiated group and signature, and complete a single-UE registration and PDU session test before collecting formal measurements.

See [PERFORMANCE-BASELINE.md](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/tls-performance-baseline/docs/PERFORMANCE-BASELINE.md).

### Integrated Four-Profile Deployment

On `feat/qkd-4profile-deploy`, review the [bootstrap script](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-4profile-deploy/scripts/bootstrap-qkd-perf-deployment.py) and [Gate 1.2 guide](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-4profile-deploy/docs/VMA-GATE-1.2-IMPLEMENTATION.md). The bootstrap is not a standalone installation from an empty host: it requires a clean committed checkout, existing hardened images, a QKDN simulator image, and existing baseline core containers. It creates an isolated experimental deployment and stops the old core containers. Review host networking, privileges, manifests, and configuration before running it on a dedicated test VM.

## Performance Evaluation

The experiment framework supports UE registration and PDU session establishment, profile verification, and core-side evidence collection. Metrics include:

| Category | Measurements |
| --- | --- |
| Functional | UE registration and PDU session success; post-run context/session cleanup |
| Latency | UE registration and PDU session establishment latency |
| Resource usage | Host and NF CPU and memory; separate QKDN resource measurements |
| Network overhead | SBI and NF-to-KME traffic; IP-layer bytes and TCP payload bytes |
| TLS | Negotiated group, authentication mode, handshake count and failures |
| QKDN | Key retrieval, prefetch, expiry/discard, API failures, and key-pool availability |

For controlled comparisons, use the same image build, workload, connection-lifetime policy, and measurement window. The Gate 1.2 documentation specifies a 60-second maximum connection age and disables fresh connections per request for all four profiles. It records QKDN and core resource usage separately and retains original packet captures.

See [latency experiment plan](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-4profile-deploy/docs/LATENCY-EXPERIMENT-PLAN.md), [latency experiment tool](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/qkd-4profile-deploy/docs/LATENCY-EXPERIMENT-TOOL.md), and [Gate 1.2 implementation](https://github.com/jiu-lin107141137/open5gs-pqc-nfv/blob/feat/vma-gate-1.2/docs/VMA-GATE-1.2-IMPLEMENTATION.md).

## Security Scope and Limitations

- This is a research prototype, not a production-certified or standards-certified quantum-safe 5G system.
- Protection targets configured SBI communications, not all 5G interfaces. The certificate-based SBI deployment uses server authentication, not mutual TLS.
- QKD key material is simulated; the platform does not demonstrate the information-theoretic security of physical QKD hardware.
- The QKD-only PSK mode does not provide forward secrecy against later compromise of the connection PSK.
- Keep generated certificates, private keys, PSKs, and deployment bundles outside version control.
- Branch-specific validation status and known limitations are recorded in the linked documentation; the existence of a branch does not imply that its complete experimental matrix has passed.

## References and Upstream Projects

- [Open5GS](https://github.com/open5gs/open5gs)
- [docker-open5gs](https://github.com/Borjis131/docker-open5gs)
- [UERANSIM](https://github.com/aligungr/UERANSIM)
- [OpenSSL](https://github.com/openssl/openssl)
- [RFC 8446 — TLS 1.3](https://www.rfc-editor.org/rfc/rfc8446)
- [NIST FIPS 203 — ML-KEM](https://doi.org/10.6028/NIST.FIPS.203)
- [NIST FIPS 204 — ML-DSA](https://doi.org/10.6028/NIST.FIPS.204)
- [ITU-T Y.3800 series — QKD networks](https://www.itu.int/rec/T-REC-Y.3800/en)
- [ETSI GS QKD 014 — REST-based key delivery API](https://www.etsi.org/deliver/etsi_gs/QKD/001_099/014/)
