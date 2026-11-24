#!/bin/sh
set -eu

warmup_seconds="${OPEN5GS_STARTUP_WARMUP_SECONDS:-10}"
case "$warmup_seconds" in
    ''|*[!0-9]*)
        echo "OPEN5GS_STARTUP_WARMUP_SECONDS must be a non-negative integer" >&2
        exit 64
        ;;
esac

nf_executable="${OPEN5GS_NF_EXECUTABLE:-}"
if [ -z "$nf_executable" ]; then
    echo "OPEN5GS_NF_EXECUTABLE is required by the QKDN warmup entrypoint" >&2
    exit 64
fi

if [ "$warmup_seconds" != 0 ]; then
    echo "Open5GS startup warmup: waiting ${warmup_seconds}s before ${nf_executable}" >&2
    sleep "$warmup_seconds"
fi

exec "$nf_executable" "$@"
