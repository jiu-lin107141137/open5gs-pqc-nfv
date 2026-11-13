#!/usr/bin/env bash
set -euo pipefail
regression_root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
export OPENSSL_CONF="$regression_root/distributed_qkdn/config/openssl.cnf"
export PYTHONPATH="$regression_root/.chat-deps:$regression_root${PYTHONPATH:+:$PYTHONPATH}"
regression_python="${QKDN_PYTHON:-python3}"
export PATH="$(dirname -- "$(command -v "$regression_python")"):$PATH"
exec "$regression_python" "$regression_root/scripts/test_distributed_regression.py" "$@"
