#!/usr/bin/env bash
set -euo pipefail
chat_root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
export OPENSSL_CONF="$chat_root/distributed_qkdn/config/openssl.cnf"
export PYTHONPATH="$chat_root/.chat-deps:$chat_root${PYTHONPATH:+:$PYTHONPATH}"
chat_python="${QKDN_PYTHON:-python3}"
export PATH="$(dirname -- "$(command -v "$chat_python")"):$PATH"
exec "$chat_python" -m distributed_qkdn.clients.chat "$@"
