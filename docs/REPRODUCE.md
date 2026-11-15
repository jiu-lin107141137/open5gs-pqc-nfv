# Reproducing the PQC-Hardened Open5GS Deployment

## 1. Overview

This document describes how to reproduce the Dockerized Open5GS deployment with post-quantum cryptography (PQC) enabled for the Service-Based Interface (SBI).

The implementation is based on Open5GS v2.7.6 and uses:

- **TLS 1.3** for SBI communication.
- **X25519MLKEM768** for hybrid post-quantum key establishment.
- **ML-DSA-65** for certificate signatures and authentication.
- **OpenSSL 3.5.4** for PQC cryptographic operations.
- **libcurl 8.16.0** for HTTPS communication between Network Functions (NFs).
- **Docker Compose** for deploying the containerized 5G Core.

The deployment includes nine SBI Network Functions, one User Plane Function (UPF), and MongoDB.

> **Security scope:** The current implementation provides server-authenticated TLS for SBI connections. It does not implement mutual TLS authentication. PQC protection applies to the configured SBI communication paths, not automatically to every interface in the 5G Core.

### 1.1 Deployment Architecture

```text
                   Docker Network: open5gs
    ┌─────────────────────────────────────────────┐
    │                                             │
    │              NRF (HTTPS/TLS 1.3)            │
    │                       │                     │
    │        ┌──────────────┼─────────────┐       │
    │        │              │             │       │
    │       AMF            SMF           AUSF     │
    │        │              │             │       │
    │       UDM            UDR           PCF      │
    │        │              │             │       │
    │       NSSF           BSF           │       │
    │                                             │
    │        SBI: TLS 1.3 + X25519MLKEM768        │
    │             + ML-DSA-65                     │
    │                                             │
    │       UPF                 MongoDB           │
    │    (User Plane)          (Database)         │
    │                                             │
    └─────────────────────────────────────────────┘
```

The diagram is conceptual. Actual communication paths depend on Open5GS configuration and NF service discovery.

## 2. Prerequisites

### 2.1 Recommended Environment

| Component | Version / Requirement |
|---|---|
| Operating system | Ubuntu 22.04 LTS |
| Architecture | x86-64 |
| Docker Engine | Recent version with BuildKit support |
| Docker Compose | Docker Compose v2 or later |
| Open5GS | v2.7.6 |
| OpenSSL | 3.5.4 |
| libcurl | 8.16.0 |
| MongoDB | 8.0 |
| Python | Python 3 |
| Git | Required |

Recommended VM resources:

| Resource | Recommendation |
|---|---|
| CPU | 4 vCPUs or more |
| RAM | 8 GB or more |
| Storage | 100 GB or more |
| Network | Internet connectivity |

The recommendations are intended to provide sufficient capacity for compiling Open5GS and its PQC dependencies.

### 2.2 Operating System Compatibility

Ubuntu 22.04 LTS is the target environment for fresh deployment verification.

During testing on Ubuntu 26.04 with Linux kernel `7.0.0-42-generic`, MongoDB 8.0 failed with:

```text
MongoDB cannot start: Linux kernel versions 6.19
and newer has a known incompatibility with this
version of MongoDB.
```

Docker containers share the host's Linux kernel. Changing the container's Ubuntu base image does not change the kernel used by MongoDB.

The recommended approach is to reproduce the deployment on Ubuntu 22.04 rather than modify the MongoDB compatibility checks.

> **Validation status:** The hardened Open5GS images, ML-DSA-65 certificates, and Docker Compose configuration were successfully built or validated on the development VM. Complete deployment on a fresh Ubuntu 22.04 VM remains to be verified.

## 3. Install Dependencies

### 3.1 Update the System

```bash
sudo apt update
sudo apt upgrade -y
```

Install essential utilities:

```bash
sudo apt install -y \
    ca-certificates \
    curl \
    git \
    python3 \
    openssl
```

### 3.2 Install Docker Engine

Install Docker Engine and the Docker Compose plugin using Docker's official Ubuntu installation instructions:

**Docker documentation:** https://docs.docker.com/engine/install/ubuntu/

After installation, verify:

```bash
sudo docker --version
sudo docker compose version
sudo docker info
```

The following instructions use `sudo docker` and do not require adding the current user to the Docker group.

## 4. Clone the Repository

Clone the repository:

```bash
git clone git@github.com:jiu-lin107141137/open5gs-pqc-nfv.git

cd open5gs-pqc-nfv
```

SSH authentication must be configured for access to the private repository.

Alternatively, use an authenticated HTTPS clone.

### 4.1 Repository Structure

The relevant files are organized as follows:

```text
open5gs-pqc-nfv/
│
├── docker/
│   └── pqc-build/
│       ├── Dockerfile
│       └── Dockerfile.base
│
├── docker-open5gs/
│   ├── .env.example
│   │
│   ├── compose-files/
│   │   └── basic/
│   │       ├── docker-compose.yaml
│   │       ├── docker-compose.tls.yaml
│   │       ├── docker-compose.tls13.yaml
│   │       ├── docker-compose.pqc-mldsa.yaml
│   │       └── docker-compose.pqc-mldsa-hardened.yaml
│   │
│   └── images/
│       ├── pqc-runtime/
│       │   └── Dockerfile
│       ├── nrf/
│       ├── amf/
│       ├── smf/
│       ├── ausf/
│       ├── udm/
│       ├── udr/
│       ├── pcf/
│       ├── nssf/
│       ├── bsf/
│       └── upf/
│
├── open5gs-pqc-mldsa-src/
│
├── scripts/
│   ├── build-hardened.sh
│   └── generate-mldsa-certs.sh
│
├── mldsa-certs/              # Generated locally; not committed
│
└── docs/
    └── REPRODUCE.md
```

Each NF directory contains a `Dockerfile.pqc-mldsa-hardened` used by the hardened build.

## 5. Build the PQC-Hardened Images

### 5.1 Build Order

The images must be built in the following order:

```text
open5gs-pqc-deps:openssl35
              │
              ▼
open5gs-pqc-runtime:noble
              │
              ▼
base-open5gs:v2.7.6-pqc-mldsa-hardened
              │
              ├── nrf
              ├── amf
              ├── smf
              ├── ausf
              ├── udm
              ├── udr
              ├── pcf
              ├── nssf
              ├── bsf
              └── upf
```

The hardened base image contains the compiled Open5GS binaries and libraries.

The individual NF images reuse these compiled artifacts.

### 5.2 Build All Images

From the repository root:

```bash
cd ~/open5gs-pqc-nfv

sudo ./scripts/build-hardened.sh
```

The script builds:

1. OpenSSL 3.5.4 and libcurl 8.16.0 dependencies.
2. PQC runtime image.
3. Hardened Open5GS base image.
4. Nine hardened SBI NF images.
5. Hardened UPF image.

The build may take considerable time depending on the available CPU and memory.

### 5.3 Verify the Images

Run:

```bash
sudo docker image ls
```

The following images should exist:

```text
open5gs-pqc-deps:openssl35
open5gs-pqc-runtime:noble

base-open5gs:v2.7.6-pqc-mldsa-hardened

nrf:v2.7.6-pqc-mldsa-hardened
amf:v2.7.6-pqc-mldsa-hardened
smf:v2.7.6-pqc-mldsa-hardened
ausf:v2.7.6-pqc-mldsa-hardened
udm:v2.7.6-pqc-mldsa-hardened
udr:v2.7.6-pqc-mldsa-hardened
pcf:v2.7.6-pqc-mldsa-hardened
nssf:v2.7.6-pqc-mldsa-hardened
bsf:v2.7.6-pqc-mldsa-hardened

upf:v2.7.6-pqc-mldsa-hardened
```

### 5.4 Verify OpenSSL PQC Support

Check the OpenSSL version:

```bash
sudo docker run --rm \
    open5gs-pqc-deps:openssl35 \
    /opt/openssl-pqc/bin/openssl version
```

List available ML-KEM and ML-DSA algorithms:

```bash
sudo docker run --rm \
    open5gs-pqc-deps:openssl35 \
    /opt/openssl-pqc/bin/openssl list \
    -kem-algorithms
```

```bash
sudo docker run --rm \
    open5gs-pqc-deps:openssl35 \
    /opt/openssl-pqc/bin/openssl list \
    -signature-algorithms
```

Confirm that ML-KEM and ML-DSA algorithms are available.

> **Naming note:** The runtime image currently uses the tag `open5gs-pqc-runtime:noble` for compatibility with the existing Dockerfiles. This tag does not necessarily identify the underlying Ubuntu release.

## 6. Generate ML-DSA-65 Certificates

Each SBI Network Function requires a certificate and private key.

The certificates are generated locally using the PQC-enabled OpenSSL installation.

### 6.1 Generate Certificates

From the repository root:

```bash
cd ~/open5gs-pqc-nfv

sudo ./scripts/generate-mldsa-certs.sh
```

The script generates:

```text
mldsa-certs/
├── ca.crt
├── ca.key
│
├── nrf.crt
├── nrf.key
├── amf.crt
├── amf.key
├── smf.crt
├── smf.key
├── ausf.crt
├── ausf.key
├── udm.crt
├── udm.key
├── udr.crt
├── udr.key
├── pcf.crt
├── pcf.key
├── nssf.crt
├── nssf.key
├── bsf.crt
└── bsf.key
```

Additional CSR and certificate-extension files may also be present.

The script refuses to overwrite existing credentials.

If the certificates have already been generated, rerunning the script produces an error similar to:

```text
ERROR: Certificate directory already contains credentials.
```

This is expected behavior.

**Do not regenerate existing certificates unless intentional certificate rotation is required.**

### 6.2 Certificate Properties

Each NF certificate uses:

| Property | Value |
|---|---|
| Public key algorithm | ML-DSA-65 |
| Signature algorithm | ML-DSA-65 |
| Subject | `CN=<nf>.open5gs.org` |
| Subject Alternative Name | `DNS:<nf>.open5gs.org` |
| Extended Key Usage | Server Authentication, Client Authentication |
| Issuer | Locally generated PQC CA |

The presence of `clientAuth` in the certificate does not imply that mutual TLS is enabled.

### 6.3 Verify Certificate Validity

Verify the NRF certificate:

```bash
sudo docker run --rm \
    -e OPENSSL_CONF=/etc/ssl/openssl.cnf \
    -v "$PWD/mldsa-certs:/certs:ro" \
    open5gs-pqc-deps:openssl35 \
    /opt/openssl-pqc/bin/openssl verify \
    -CAfile /certs/ca.crt \
    -verify_hostname nrf.open5gs.org \
    -purpose sslserver \
    /certs/nrf.crt
```

Expected:

```text
/certs/nrf.crt: OK
```

Inspect its properties:

```bash
sudo docker run --rm \
    -e OPENSSL_CONF=/etc/ssl/openssl.cnf \
    -v "$PWD/mldsa-certs:/certs:ro" \
    open5gs-pqc-deps:openssl35 \
    /opt/openssl-pqc/bin/openssl x509 \
    -in /certs/nrf.crt \
    -noout -text
```

Confirm:

```text
Signature Algorithm: ML-DSA-65
Public Key Algorithm: ML-DSA-65
DNS:nrf.open5gs.org
```

### 6.4 Protect Private Keys

The following files must never be committed:

```text
mldsa-certs/*.key
mldsa-certs/ca.key
```

Verify that Git ignores the generated credentials:

```bash
git check-ignore mldsa-certs/ca.key
git check-ignore mldsa-certs/nrf.key
```

Certificates are generated separately on each deployment.

The CA private key must remain protected because it can be used to issue certificates trusted by the deployment.

## 7. Configure the Environment

### 7.1 Create `.env`

From the repository root:

```bash
cp docker-open5gs/.env.example docker-open5gs/.env
```

Edit:

```bash
nano docker-open5gs/.env
```

The configuration should include:

```dotenv
OPEN5GS_VERSION=v2.7.6
UBUNTU_VERSION=jammy

MONGODB_VERSION=8.0
NODE_VERSION=20

DOCKER_HOST_IP=<VM_IP_ADDRESS>

TLS_CERT_DIR=<ABSOLUTE_REPOSITORY_PATH>/certs
MLDSA_CERT_DIR=<ABSOLUTE_REPOSITORY_PATH>/mldsa-certs
```

Replace the placeholders with actual values.

### 7.2 Determine the VM IP Address

Run:

```bash
hostname -I
```

Choose the VM's network-facing IP address, not a Docker bridge address.

For example:

```dotenv
DOCKER_HOST_IP=192.168.18.128
```

The actual IP address depends on the VM's network configuration.

### 7.3 Configure Certificate Paths

For a repository located at:

```text
/home/user/open5gs-pqc-nfv
```

Use:

```dotenv
TLS_CERT_DIR=/home/user/open5gs-pqc-nfv/certs
MLDSA_CERT_DIR=/home/user/open5gs-pqc-nfv/mldsa-certs
```

The hardened deployment mounts the ML-DSA certificate directory at:

```text
/etc/open5gs/tls
```

inside each SBI NF container.

The mount must be read-only.

> The legacy `TLS_CERT_DIR` variable is retained because the deployment includes the original TLS Compose overlay. The hardened ML-DSA overlay should determine the final certificate mount.

## 8. Validate Docker Compose

### 8.1 Define the Compose Command

Change to:

```bash
cd ~/open5gs-pqc-nfv/docker-open5gs
```

Define:

```bash
COMPOSE=(
    sudo docker compose
    --env-file .env
    -f compose-files/basic/docker-compose.yaml
    -f compose-files/basic/docker-compose.tls.yaml
    -f compose-files/basic/docker-compose.tls13.yaml
    -f compose-files/basic/docker-compose.pqc-mldsa.yaml
    -f compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml
)
```

The Compose files are applied in the listed order.

Later files override or extend settings from earlier files.

### 8.2 Validate the Configuration

Run:

```bash
"${COMPOSE[@]}" config --quiet
```

Successful validation produces no output.

### 8.3 Verify Hardened Images

Inspect the resolved configuration:

```bash
"${COMPOSE[@]}" config | grep -E \
    'image:|dockerfile:'
```

Confirm that all nine SBI NFs and UPF use their hardened image tags.

For example:

```text
image: nrf:v2.7.6-pqc-mldsa-hardened
```

### 8.4 Verify Certificate Mounts

Inspect NRF:

```bash
"${COMPOSE[@]}" config | grep -A 40 '^  nrf:'
```

Confirm that the certificate directory is mounted as:

```yaml
volumes:
  - type: bind
    source: /absolute/path/to/mldsa-certs
    target: /etc/open5gs/tls
    read_only: true
```

Also confirm that the NRF network alias is:

```text
nrf.open5gs.org
```

### 8.5 Verify Build Definitions

The hardened Compose overlay should reference:

```text
Dockerfile.pqc-mldsa-hardened
```

for each hardened NF and UPF.

If the merged configuration still references the original `Dockerfile`, do not use `docker compose up --build`.

Use the dedicated build script and deploy with `--no-build`.

## 9. Deploy MongoDB

### 9.1 Pull MongoDB

```bash
sudo docker pull mongo:8.0
```

Verify:

```bash
sudo docker image inspect mongo:8.0 \
    --format '{{.RepoTags}}'
```

### 9.2 Start MongoDB

From the `docker-open5gs` directory:

```bash
"${COMPOSE[@]}" up -d --no-build db
```

Inspect its status:

```bash
"${COMPOSE[@]}" ps -a db
```

Inspect logs:

```bash
"${COMPOSE[@]}" logs --tail=50 db
```

The database must remain running before continuing.

A successful container creation message alone does not guarantee that MongoDB started successfully.

### 9.3 Verify Database Connectivity

Once the container is running:

```bash
sudo docker exec db \
    mongosh --quiet \
    --eval 'db.adminCommand({ping: 1})'
```

Expected:

```javascript
{ ok: 1 }
```

If MongoDB exits with a kernel incompatibility error, verify:

```bash
uname -r
```

Use a supported host environment rather than bypassing MongoDB's compatibility checks.

## 10. Deploy Open5GS

### 10.1 Start NRF

Start NRF first:

```bash
"${COMPOSE[@]}" up -d --no-build --no-deps nrf
```

Inspect:

```bash
"${COMPOSE[@]}" ps -a nrf
```

```bash
"${COMPOSE[@]}" logs --tail=100 nrf
```

Confirm that NRF remains running and that its HTTPS SBI endpoint starts successfully.

### 10.2 Start the Remaining SBI Network Functions

```bash
"${COMPOSE[@]}" up -d --no-build --no-deps \
    amf smf ausf udm udr pcf nssf bsf
```

### 10.3 Start UPF

```bash
"${COMPOSE[@]}" up -d --no-build --no-deps upf
```

### 10.4 Verify All Containers

```bash
"${COMPOSE[@]}" ps -a
```

Expected services:

```text
db
nrf
amf
smf
ausf
udm
udr
pcf
nssf
bsf
upf
```

All eleven containers should remain running.

If any container exits, inspect its logs before proceeding.

### 10.5 UDM Home-Network Credentials

The hardened UDM image does not bundle Home Network (HN) private keys.

If the UDM configuration requires these credentials, they must be provisioned separately.

Do not commit HN private keys or disable required SUCI security functionality merely to make the container start.

## 11. Verify PQC TLS Communication

Successful container startup does not prove that PQC TLS is being negotiated.

The following checks verify the actual security properties of the SBI connections.

### 11.1 Inspect TLS Logs

Run:

```bash
"${COMPOSE[@]}" logs \
    nrf amf smf ausf udm udr pcf nssf bsf \
    2>&1 | grep -Ei \
    'SBI-TLS|PQC-TLS|TLSv1.3|X25519MLKEM768|mldsa65|handshake'
```

Expected successful handshake properties:

| Property | Expected value |
|---|---|
| TLS version | TLS 1.3 |
| Key exchange group | X25519MLKEM768 |
| Certificate signature | ML-DSA-65 |
| Cipher suite | TLS_AES_256_GCM_SHA384 |

An example of the expected diagnostic output is:

```text
[PQC-TLS] Handshake completed:
TLS=TLSv1.3,
Group=X25519MLKEM768,
Cipher=TLS_AES_256_GCM_SHA384
```

This example is based on the earlier working deployment and must be independently verified on the new VM.

### 11.2 Verify TLS Using OpenSSL

Run the following from the repository root after NRF is running:

```bash
cd ~/open5gs-pqc-nfv
```

Use a temporary container attached to the Open5GS Docker network:

```bash
sudo docker run --rm \
    --network open5gs \
    -e OPENSSL_CONF=/etc/ssl/openssl.cnf \
    -v "$PWD/mldsa-certs:/certs:ro" \
    open5gs-pqc-deps:openssl35 \
    /opt/openssl-pqc/bin/openssl s_client \
    -connect nrf.open5gs.org:443 \
    -servername nrf.open5gs.org \
    -CAfile /certs/ca.crt \
    -verify_hostname nrf.open5gs.org \
    -verify_return_error \
    -tls1_3 \
    -groups X25519MLKEM768 \
    -brief
```

**Important:** Port `443` is an example. Determine the actual NRF HTTPS listening port from the resolved Open5GS configuration and replace it if necessary.

Verify that the output reports:

```text
Protocol version: TLSv1.3
```

and the expected negotiated hybrid group.

Also verify that certificate-chain and hostname verification succeed.

The certificate signature algorithm should be ML-DSA-65.

### 11.3 Verify NF Registration

Check NRF logs:

```bash
cd ~/open5gs-pqc-nfv/docker-open5gs

"${COMPOSE[@]}" logs --tail=200 nrf
```

Confirm that the expected NFs register successfully.

For the complete nine-NF SBI deployment, NRF should discover the other eight SBI NFs.

NF registration should be verified through NRF logs or an authenticated NRF API query.

### 11.4 Negative Security Tests

After confirming successful connections, test that weaker or invalid configurations are rejected.

Recommended tests:

| Test | Expected result |
|---|---|
| TLS 1.2-only client | Rejected |
| Classical X25519-only key exchange | Rejected |
| Untrusted CA | Rejected |
| Incorrect hostname | Rejected |
| RSA-only signature algorithms | Rejected |
| TLS 1.3 + X25519MLKEM768 + trusted ML-DSA-65 certificate | Accepted |

These tests should be performed using the actual hardened endpoints.

A successful OpenSSL algorithm listing alone does not demonstrate that the network enforces the required security properties.

## 12. Stop the Deployment

Stop and remove the containers:

```bash
cd ~/open5gs-pqc-nfv/docker-open5gs

"${COMPOSE[@]}" down
```

This preserves the MongoDB named volumes.

To remove containers and named volumes:

```bash
"${COMPOSE[@]}" down -v
```

**Warning:** Removing volumes deletes stored MongoDB data. Use `down -v` only when the data is no longer needed.

## 13. Troubleshooting

### 13.1 Missing Base Image

Error:

```text
pull access denied for base-open5gs:v2.7.6
```

Cause:

The original Dockerfile references an image that has not been built.

Solution:

Use the hardened Dockerfiles and build the hardened base image before the individual NF images.

### 13.2 Missing OpenSSL Configuration

Error:

```text
Can't open "/opt/openssl-pqc/ssl/openssl.cnf"
```

Cause:

The custom OpenSSL installation cannot find its configuration file.

Solution:

Set:

```bash
OPENSSL_CONF=/etc/ssl/openssl.cnf
```

inside the container, provided that file exists.

The certificate-generation script should already handle this.

### 13.3 Missing TLS or HN Private Keys During Build

Errors may reference:

```text
configs/open5gs/tls/*.key
configs/open5gs/hnet/*.key
```

The repository intentionally excludes private keys.

The hardened build disables installation of bundled TLS and HN credentials using the Meson options:

```text
-Dinstall_tls_credentials=false
-Dinstall_hnet_credentials=false
```

TLS certificates are generated separately and mounted into the containers.

HN credentials must be provisioned separately if required.

### 13.4 MongoDB Kernel Incompatibility

Error:

```text
MongoDB cannot start: Linux kernel versions 6.19
and newer has a known incompatibility
```

Cause:

The MongoDB image is incompatible with the host kernel.

Solution:

Use a compatible operating system and kernel, such as the targeted Ubuntu 22.04 deployment environment.

### 13.5 NF Container Exits

Inspect the service logs:

```bash
"${COMPOSE[@]}" logs --tail=100 <service>
```

Common causes include:

- Missing certificate files.
- Incorrect certificate permissions.
- Incorrect SBI configuration.
- Unavailable dependencies.
- Missing HN credentials.
- TLS certificate verification failures.

### 13.6 Incorrect Docker Compose Build Definition

If the resolved configuration contains:

```yaml
dockerfile: Dockerfile
```

for a hardened NF, the original build definition may still be active.

Correct the hardened Compose overlay or use:

```bash
"${COMPOSE[@]}" up -d --no-build
```

after building images with the dedicated script.

## 14. Reproducibility Checklist

### Build Verification

- [ ] Ubuntu 22.04 environment prepared.
- [ ] Docker Engine and Compose installed.
- [ ] Repository cloned successfully.
- [ ] OpenSSL 3.5.4 dependency image built.
- [ ] libcurl 8.16.0 dependency image built.
- [ ] Hardened Open5GS base image built.
- [ ] Nine hardened SBI NF images built.
- [ ] Hardened UPF image built.

### Certificate Verification

- [ ] ML-DSA-65 CA generated.
- [ ] Nine NF certificates generated.
- [ ] Certificate-chain verification passed.
- [ ] Hostname verification passed.
- [ ] Certificate signature algorithm confirmed.
- [ ] Private keys excluded from Git.

### Deployment Verification

- [ ] Docker Compose configuration validated.
- [ ] Hardened images selected for all Open5GS services.
- [ ] ML-DSA certificate mounts verified.
- [ ] MongoDB started successfully.
- [ ] All eleven containers remain running.
- [ ] Expected NFs registered with NRF.

### Security Verification

- [ ] TLS 1.3 negotiated.
- [ ] X25519MLKEM768 negotiated.
- [ ] ML-DSA-65 certificate authentication verified.
- [ ] Certificate-chain verification enforced.
- [ ] Hostname verification enforced.
- [ ] TLS 1.2-only connections rejected.
- [ ] Classical-only key exchange rejected.
- [ ] Invalid CA rejected.
- [ ] Incorrect hostname rejected.
- [ ] RSA-only signature algorithms rejected.

## 15. Validation Status

The following results were obtained during development:

| Test | Result |
|---|---|
| PQC OpenSSL dependency build | Passed |
| PQC runtime image build | Passed |
| Hardened Open5GS base build | Passed |
| Nine hardened SBI NF image builds | Passed |
| Hardened UPF image build | Passed |
| ML-DSA-65 certificate generation | Passed |
| NRF certificate verification | Passed |
| Docker Compose validation | Passed |
| MongoDB startup on Ubuntu 26.04 / kernel 7.0 | Failed: kernel incompatibility |
| Full deployment on fresh Ubuntu 22.04 | Pending |
| Live PQC TLS verification on fresh Ubuntu 22.04 | Pending |

Earlier development on a separate Ubuntu 22.04 VM demonstrated successful TLS 1.3 connections with X25519MLKEM768 and ML-DSA-65 certificates.

Those earlier results do not replace independent validation of the freshly cloned repository.

## 16. Expected Outcome

A successful reproduction should demonstrate:

1. All eleven containers start and remain operational.
2. All expected SBI Network Functions register with NRF.
3. SBI HTTPS connections negotiate TLS 1.3.
4. The negotiated key exchange uses X25519MLKEM768.
5. Server certificates use ML-DSA-65.
6. Certificate-chain and hostname verification are enforced.
7. Connections that violate the required TLS security policy are rejected.

The final objective is a reproducible Dockerized Open5GS deployment that enforces hybrid post-quantum key establishment and post-quantum certificate authentication for its configured SBI communications.
