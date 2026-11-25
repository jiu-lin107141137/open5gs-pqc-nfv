#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOCKER_BIN="${DOCKER_BIN:-docker}"
OPENSSL_PQC_IMAGE="${OPENSSL_PQC_IMAGE:-open5gs-pqc-deps:openssl35}"
SMOKE_SOURCE="$ROOT_DIR/docker/pqc-build/openssl-tls13-psk-smoke.c"

if ! "$DOCKER_BIN" image inspect "$OPENSSL_PQC_IMAGE" >/dev/null 2>&1; then
    echo "Cannot access or find image: $OPENSSL_PQC_IMAGE" >&2
    echo "If Docker reports permission denied, rerun this script with sudo." >&2
    echo "If the image is absent, build only the OpenSSL dependencies with:" >&2
    echo "  sudo docker build --build-arg OPENSSL_VERSION=3.5.4 \\" >&2
    echo "    --build-arg CURL_VERSION=8.16.0 -t open5gs-pqc-deps:openssl35 \\" >&2
    echo "    -f docker/pqc-build/Dockerfile docker/pqc-build" >&2
    exit 1
fi

exec "$DOCKER_BIN" run --rm --read-only \
    --tmpfs /tmp:rw,exec,nosuid,size=64m \
    -v "$SMOKE_SOURCE:/tmp/openssl-tls13-psk-smoke.c:ro" \
    --entrypoint /bin/sh "$OPENSSL_PQC_IMAGE" -ec '
        openssl version
        cc -std=c11 -Wall -Wextra -Werror -O2 \
            -I/opt/openssl-pqc/include \
            /tmp/openssl-tls13-psk-smoke.c \
            -L/opt/openssl-pqc/lib64 -L/opt/openssl-pqc/lib \
            -Wl,-rpath,/opt/openssl-pqc/lib64 \
            -Wl,-rpath,/opt/openssl-pqc/lib \
            -lssl -lcrypto -pthread \
            -o /tmp/openssl-tls13-psk-smoke
        /tmp/openssl-tls13-psk-smoke success X25519MLKEM768
        /tmp/openssl-tls13-psk-smoke mismatch X25519MLKEM768
        /tmp/openssl-tls13-psk-smoke psk-ke X25519
    '
