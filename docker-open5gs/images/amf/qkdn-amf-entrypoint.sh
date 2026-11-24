#!/usr/bin/env bash
set -euo pipefail

: "${QKDN_BUNDLE:=/opt/qkdn/node-a}"
: "${QKDN_STATE_DIR:=/var/lib/qkdn}"
: "${QKDN_PYTHON:=/opt/qkdn-python/bin/python3}"

if [[ ! -x "$QKDN_BUNDLE/run.sh" ]]; then
    echo "QKDN node bundle missing or not executable: $QKDN_BUNDLE/run.sh" >&2
    exit 1
fi
mkdir -p "$QKDN_STATE_DIR"

amf_pid=
qkdn_pid=
stop_children() {
    trap - TERM INT
    [[ -z "$amf_pid" ]] || kill -TERM "$amf_pid" 2>/dev/null || true
    [[ -z "$qkdn_pid" ]] || kill -TERM "$qkdn_pid" 2>/dev/null || true
    [[ -z "$amf_pid" ]] || wait "$amf_pid" 2>/dev/null || true
    [[ -z "$qkdn_pid" ]] || wait "$qkdn_pid" 2>/dev/null || true
}
trap stop_children TERM INT

QKDN_PYTHON="$QKDN_PYTHON" QKDN_STATE_DIR="$QKDN_STATE_DIR" \
    bash "$QKDN_BUNDLE/run.sh" &
qkdn_pid=$!
if [[ "${DISABLE_CHECKSUM_OFFLOADING:-}" == "TRUE" ]]; then
    ethtool -K eth0 rx off tx off
fi
open5gs-amfd "$@" &
amf_pid=$!

# If either service exits, stop the other and propagate the first exit status.
set +e
wait -n "$amf_pid" "$qkdn_pid"
result=$?
set -e
stop_children
exit "$result"
