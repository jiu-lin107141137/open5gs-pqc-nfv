#!/usr/bin/env bash
# Source this file after generating qkdn/dist/open5gs-all-nf.
_repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
_qkdn_bundle_root="${_repo_root}/qkdn/dist/open5gs-all-nf/bundles"

export QKDN_DOCKER_NETWORK=qkdn-open5gs-all-nf_qkdn
export QKDN_SAE_NRF_BUNDLE="${_qkdn_bundle_root}/sae-SAE-NRF"
export QKDN_SAE_AMF_BUNDLE="${_qkdn_bundle_root}/sae-SAE-AMF"
export QKDN_SAE_SMF_BUNDLE="${_qkdn_bundle_root}/sae-SAE-SMF"
export QKDN_SAE_AUSF_BUNDLE="${_qkdn_bundle_root}/sae-SAE-AUSF"
export QKDN_SAE_UDM_BUNDLE="${_qkdn_bundle_root}/sae-SAE-UDM"
export QKDN_SAE_UDR_BUNDLE="${_qkdn_bundle_root}/sae-SAE-UDR"
export QKDN_SAE_PCF_BUNDLE="${_qkdn_bundle_root}/sae-SAE-PCF"
export QKDN_SAE_NSSF_BUNDLE="${_qkdn_bundle_root}/sae-SAE-NSSF"
export QKDN_SAE_BSF_BUNDLE="${_qkdn_bundle_root}/sae-SAE-BSF"

unset _repo_root _qkdn_bundle_root
