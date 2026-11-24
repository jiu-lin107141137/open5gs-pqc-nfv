# QKDN-only Open5GS profile

This profile keeps the Open5GS QKDN external-PSK SBI integration and ETSI GS QKD 014 key delivery, while using classical X25519 and ECDSA P-256 for TLS authentication/key agreement. It does not negotiate ML-KEM or ML-DSA on the SBI or QKDN API/control-plane TLS links. The UPF has no SBI/QKDN TLS path; its separate `qkdn-only` tag is included so the compose stack can start without relying on the default image tag. The existing `pqc-mldsa-qkdn` profile and image tags remain available unchanged.

## Build the Open5GS images

The host needs the already-used `open5gs-pqc-deps:openssl35` and `open5gs-pqc-runtime:noble` images. The build creates distinct `*-qkdn-only` tags:

```bash
./scripts/build-open5gs-qkdn-only-images.sh
```

## Provision classical Open5GS mTLS certificates

```bash
./scripts/generate-ecdsa-certs.sh
```

The script refuses to overwrite existing credentials. Its output directory defaults to `ecdsa-certs/`; override it with `ECDSA_CERT_DIR=/absolute/path`.

## Generate a classical QKDN deployment

```bash
PYTHONPATH=qkdn python3 -m distributed_qkdn.deployment.docker_setup \
  --config qkdn/distributed_qkdn/config/open5gs_all_nf.json \
  --output qkdn/dist-qkdn-only \
  --project open5gs-qkdn-only \
  --tls-profile classical
```

This creates a separate PKI, bundle tree and Docker network. It does not overwrite `qkdn/dist/open5gs-all-nf` or its PQC credentials. The generated bundle uses TLS 1.3, X25519 and ECDSA P-256 for mutual TLS.

Start its QKDN controller and nodes:

```bash
sudo docker compose -f qkdn/dist-qkdn-only/compose.json \
  up -d manager node-a node-b node-c node-d node-e node-f node-g node-h node-i
```

## Start the QKDN-only 5G Core

```bash
source scripts/open5gs-qkdn-only-env.sh
sudo --preserve-env=QKDN_DOCKER_NETWORK,TLS_CERT_DIR,OPEN5GS_TLS_GROUP,OPEN5GS_TLS_SIGALGS,OPEN5GS_QKDN_TLS_GROUP,OPEN5GS_QKDN_TLS_SIGALGS,OPEN5GS_STARTUP_WARMUP_SECONDS,QKDN_SAE_NRF_BUNDLE,QKDN_SAE_AMF_BUNDLE,QKDN_SAE_SMF_BUNDLE,QKDN_SAE_AUSF_BUNDLE,QKDN_SAE_UDM_BUNDLE,QKDN_SAE_UDR_BUNDLE,QKDN_SAE_PCF_BUNDLE,QKDN_SAE_NSSF_BUNDLE,QKDN_SAE_BSF_BUNDLE \
  docker compose --env-file docker-open5gs/.env.example \
  -f docker-open5gs/compose-files/basic/docker-compose.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.qkdn-only-all-nf.yaml \
  up -d
```

The `upf:v2.7.6` and UERANSIM setup follow the regular all-NF instructions. The QKDN overlay maps only Open5GS control-plane NF images to the dedicated QKDN-only tags.

## Verify the profile

- Check containers use `*:v2.7.6-qkdn-only` images and log successful NF registration.
- KME status/API calls should succeed with each SAE's generated classical QKDN bundle.
- SBI TLS uses X25519, ECDSA P-256 and the QKDN-provided external PSK for key establishment. A successful UE registration/PDU session confirms the normal core path remains operational.
- To compare with PQC+QKDN, stop this compose stack and use the existing PQC+QKDN compose overlay and `mldsa-certs`/PQC QKDN bundles. Do not run both overlays on the same named `open5gs` network simultaneously.

`OpenSSL 3.5` remains the underlying library build. That does not itself mean PQC is used: this profile explicitly configures classical TLS groups/signatures and its generated QKDN TLS config excludes PQC algorithms.
