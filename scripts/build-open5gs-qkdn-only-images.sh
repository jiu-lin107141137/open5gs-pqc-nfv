#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

# Reuses the OpenSSL 3.5 dependency/runtime images already built for the PQC run.
tar -cf - docker/pqc-build/Dockerfile.base open5gs-pqc-mldsa-src | \
    docker build -f docker/pqc-build/Dockerfile.base \
        -t base-open5gs:v2.7.6-qkdn-only -

for nf in nrf amf smf ausf udm udr pcf nssf bsf upf; do
    echo "Building ${nf}:v2.7.6-qkdn-only"
    docker build \
        --build-arg OPEN5GS_BUILDER_IMAGE=base-open5gs:v2.7.6-qkdn-only \
        -f "docker-open5gs/images/${nf}/Dockerfile.pqc-mldsa-hardened" \
        -t "${nf}:v2.7.6-qkdn-only" "docker-open5gs/images/${nf}"
done

echo "QKDN-only Open5GS NF images built."
