#!/usr/bin/env bash
# Original asyncio-paced seven-node simulation and dashboard.
set -euo pipefail
sim_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  cat <<'HELP'
Usage: bash scripts/run_seven_node_simulation.sh [dashboard options]
Starts the original seven-node simulator with key delivery and chat bundles.
Defaults: localhost:8765, duration 3600 seconds, a new .chat-sessions directory.
Options include --duration SECONDS, --port PORT, --session-dir NEW_DIRECTORY,
--etsi-bind 0.0.0.0 and --public-host IP for remote chat clients.
Relative paths are resolved against the repository root. Ctrl-C stops the run.
HELP
  exit 0
fi
if [[ "${CONDA_DEFAULT_ENV:-}" != "netSquid" ]]; then
  if command -v conda >/dev/null 2>&1; then
    exec conda run --no-capture-output -n netSquid bash "$sim_root/scripts/run_seven_node_simulation.sh" "$@"
  fi
  echo 'Activate the environment first: conda activate netSquid' >&2
  exit 1
fi
cd "$sim_root"
export OPENSSL_CONF="$sim_root/qkdn_simulator/gateway/openssl.cnf"
export PYTHONPATH="$sim_root${PYTHONPATH:+:$PYTHONPATH}"
# The dashboard creates this directory; never reuse another run's credentials.
sim_session=".chat-sessions/local-$(date +%Y%m%d-%H%M%S)-$$"
exec python -m qkdn_simulator.dashboard --key-delivery --duration 3600 \
  --session-dir "$sim_session" "$@"
