#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DOCKER="${DOCKER:-docker}"

OPENSSL_VERSION="3.5.4"
CURL_VERSION="8.16.0"
OPEN5GS_VERSION="v2.7.6"

NFS=(nrf amf smf ausf udm udr pcf nssf bsf)

echo "=== Building PQC dependencies ==="

"$DOCKER" build \
  --build-arg OPENSSL_VERSION="$OPENSSL_VERSION" \
  --build-arg CURL_VERSION="$CURL_VERSION" \
  -t open5gs-pqc-deps:openssl35 \
  -f docker/pqc-build/Dockerfile \
  docker/pqc-build

echo "=== Building PQC runtime ==="

"$DOCKER" build \
  -t open5gs-pqc-runtime:noble \
  -f docker-open5gs/images/pqc-runtime/Dockerfile \
  docker-open5gs/images/pqc-runtime

echo "=== Building hardened Open5GS base ==="

"$DOCKER" build \
  -t "base-open5gs:${OPEN5GS_VERSION}-pqc-mldsa-hardened" \
  -f docker/pqc-build/Dockerfile.base \
  .

echo "=== Building hardened SBI NFs ==="

for nf in "${NFS[@]}"; do
  echo "Building $nf..."

  "$DOCKER" build \
    -t "${nf}:${OPEN5GS_VERSION}-pqc-mldsa-hardened" \
    -f "docker-open5gs/images/${nf}/Dockerfile.pqc-mldsa-hardened" \
    "docker-open5gs/images/${nf}"
done

echo "=== Building hardened UPF ==="

"$DOCKER" build \
  --build-arg UBUNTU_VERSION=jammy \
  -t "upf:${OPEN5GS_VERSION}-pqc-mldsa-hardened" \
  -f docker-open5gs/images/upf/Dockerfile.pqc-mldsa-hardened \
  docker-open5gs/images/upf

echo "=== Build completed ==="
