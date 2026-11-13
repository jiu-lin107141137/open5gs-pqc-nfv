#!/usr/bin/env bash
set -euo pipefail
chat_root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
export OPENSSL_CONF="$chat_root/qkdn_simulator/gateway/openssl.cnf"
export PYTHONPATH="$chat_root/.chat-deps:$chat_root${PYTHONPATH:+:$PYTHONPATH}"
exec python -m qkdn_simulator.chat "$@"
