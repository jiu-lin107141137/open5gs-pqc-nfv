#!/usr/bin/env bash
# Local distributed QKDN: manager, independent nodes and their HAProxy processes.
set -euo pipefail
sim_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  cat <<'HELP'
Usage: bash scripts/run_local_simulation.sh [--config FILE] [--state-dir DIR]
Defaults: distributed_qkdn/config/relay_example.json
          distributed_qkdn/.state/relay-runtime
Run in conda environment netSquid. Missing test PKI is created automatically;
existing PKI and persistent state are preserved. Ctrl-C stops all deployments.
Relative paths are resolved against the repository root.
HELP
  exit 0
fi
if [[ "${CONDA_DEFAULT_ENV:-}" != "netSquid" ]]; then
  if command -v conda >/dev/null 2>&1; then
    exec conda run --no-capture-output -n netSquid bash "$sim_root/scripts/run_local_simulation.sh" "$@"
  fi
  echo 'Activate the environment first: conda activate netSquid' >&2
  exit 1
fi
cd "$sim_root"
export OPENSSL_CONF="$sim_root/distributed_qkdn/config/openssl.cnf"
export PYTHONPATH="$sim_root${PYTHONPATH:+:$PYTHONPATH}"
exec python - "$@" <<'PY'
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from distributed_qkdn.config import load

parser = argparse.ArgumentParser()
parser.add_argument('--config', default='distributed_qkdn/config/relay_example.json')
parser.add_argument('--state-dir', default='distributed_qkdn/.state/relay-runtime')
args = parser.parse_args()
config_path = str(Path(args.config).resolve())
config = load(config_path)
if any(e['host'] != '127.0.0.1' or e['bind'] != '127.0.0.1'
       for e in [config['controller'], *config['nodes']]):
    parser.error('local simulation requires loopback endpoints')
if not shutil.which(config['haproxy']):
    parser.error('configured HAProxy executable is unavailable')
pki = Path(config['pki'])
if not pki.exists():
    subprocess.run([sys.executable, '-m', 'distributed_qkdn.utils', 'init-pki',
                    '--config', config_path], check=True)
else:
    print(f'Preserving existing PKI: {pki}', flush=True)
    certificates = list(pki.glob('*.crt'))
    if not certificates:
        parser.error('existing PKI has no certificates; inspect it before starting')
    for cert in certificates:
        result = subprocess.run(['openssl', 'x509', '-in', str(cert), '-checkend', '0', '-noout'],
                                capture_output=True)
        if result.returncode:
            parser.error(f'expired or invalid certificate: {cert}; provision a new PKI/config explicitly')
print('Starting local manager and nodes: ' + ', '.join(n['id'] for n in config['nodes']), flush=True)
print('Persistent state: ' + str(Path(args.state_dir).resolve()), flush=True)
if config.get('dashboard', {}).get('enabled'):
    port = config['dashboard']['port']
    print(f'Dashboard: http://127.0.0.1:{port}' if port else 'Dashboard uses an automatically selected port; see manager output.', flush=True)
print('Press Ctrl-C to stop all deployments.', flush=True)
os.execv(sys.executable, [sys.executable, '-m', 'distributed_qkdn.tools.local_deployment',
                         '--config', config_path, '--state-dir', str(Path(args.state_dir).resolve())])
PY
