#!/usr/bin/env bash
# Start the two desktop SAE clients for one running seven-node session.
set -euo pipefail
chat_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo 'Usage: bash scripts/run_local_sae_pair.sh SESSION_DIRECTORY'
  echo 'Example: bash scripts/run_local_sae_pair.sh .chat-sessions/demo9'
  echo 'Start the simulator first and wait for Chat bundles ready. Ctrl-C stops both clients.'
  exit 0
fi
if [[ $# != 1 ]]; then
  echo 'Usage: bash scripts/run_local_sae_pair.sh SESSION_DIRECTORY' >&2
  exit 2
fi
if [[ "${CONDA_DEFAULT_ENV:-}" != "netSquid" ]]; then
  if command -v conda >/dev/null 2>&1; then
    exec conda run --no-capture-output -n netSquid bash "$chat_root/scripts/run_local_sae_pair.sh" "$@"
  fi
  echo 'Activate the environment first: conda activate netSquid' >&2
  exit 1
fi
cd "$chat_root"
chat_session="$1"
for party in alice bob; do
  if [[ ! -f "$chat_session/$party/client.json" ]]; then
    echo "Missing $party bundle in $chat_session. Wait for Chat bundles ready or check the session directory." >&2
    exit 1
  fi
done
chat_pids=()
cleanup() {
  trap - EXIT INT TERM
  for pid in "${chat_pids[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then kill "$pid" 2>/dev/null || true; fi
  done
  for pid in "${chat_pids[@]}"; do wait "$pid" 2>/dev/null || true; done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
bash "$chat_root/scripts/run_chat.sh" --bundle "$chat_session/alice" \
  --listen-host 127.0.0.1 --listen-port 9101 --peer-host 127.0.0.1 --peer-port 9102 --kme-host 127.0.0.1 &
chat_pids+=("$!")
bash "$chat_root/scripts/run_chat.sh" --bundle "$chat_session/bob" \
  --listen-host 127.0.0.1 --listen-port 9102 --peer-host 127.0.0.1 --peer-port 9101 --kme-host 127.0.0.1 &
chat_pids+=("$!")
# Closing either client ends the pair; the simulator stays running.
wait -n "${chat_pids[@]}"
