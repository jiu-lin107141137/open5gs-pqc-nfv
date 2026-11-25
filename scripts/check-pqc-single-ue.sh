#!/usr/bin/env bash
# Switch the project to PQC, validate core and attach, then run the same diagnostic.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/check-pqc-single-ue.sh'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo 'Switching classical → PQC. Existing UE connection will be interrupted.'
bash "$ROOT_DIR/scripts/restart-classical-core.sh" pqc
bash "$ROOT_DIR/scripts/start-single-ue.sh"
python3 "$ROOT_DIR/scripts/check-reregistration.py"
echo 'PQC_SINGLE_UE_DIAGNOSTIC_COMPLETE'
