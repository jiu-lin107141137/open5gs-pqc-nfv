#!/usr/bin/env bash
# Source this after creating qkdn/dist/open5gs-qkdn-only.
_repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
_bundle_root="${_repo_root}/qkdn/dist-qkdn-only/bundles"

export QKDN_DOCKER_NETWORK=open5gs-qkdn-only_qkdn
export TLS_CERT_DIR="${_repo_root}/ecdsa-certs"
export OPEN5GS_TLS_GROUP=X25519
export OPEN5GS_TLS_SIGALGS=ecdsa_secp256r1_sha256
export OPEN5GS_QKDN_TLS_GROUP=X25519
export OPEN5GS_QKDN_TLS_SIGALGS=ecdsa_secp256r1_sha256
export OPEN5GS_STARTUP_WARMUP_SECONDS="${OPEN5GS_STARTUP_WARMUP_SECONDS:-10}"
export QKDN_SAE_NRF_BUNDLE="${_bundle_root}/sae-SAE-NRF"
export QKDN_SAE_AMF_BUNDLE="${_bundle_root}/sae-SAE-AMF"
export QKDN_SAE_SMF_BUNDLE="${_bundle_root}/sae-SAE-SMF"
export QKDN_SAE_AUSF_BUNDLE="${_bundle_root}/sae-SAE-AUSF"
export QKDN_SAE_UDM_BUNDLE="${_bundle_root}/sae-SAE-UDM"
export QKDN_SAE_UDR_BUNDLE="${_bundle_root}/sae-SAE-UDR"
export QKDN_SAE_PCF_BUNDLE="${_bundle_root}/sae-SAE-PCF"
export QKDN_SAE_NSSF_BUNDLE="${_bundle_root}/sae-SAE-NSSF"
export QKDN_SAE_BSF_BUNDLE="${_bundle_root}/sae-SAE-BSF"

unset _repo_root _bundle_root
