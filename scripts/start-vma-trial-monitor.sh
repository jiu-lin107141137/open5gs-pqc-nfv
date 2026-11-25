#!/usr/bin/env bash
# Start a bounded read-only monitoring envelope; return after initial samples.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/start-vma-trial-monitor.sh'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DURATION="${1:-900}"
[[ "$DURATION" =~ ^[0-9]+$ ]] && [ "$DURATION" -ge 120 ] || { echo 'duration must be an integer >=120s'; exit 1; }
if pgrep -f "^python3 $ROOT_DIR/scripts/collect-vma-trial.py" > /dev/null; then
 echo 'An existing collector is running. Do not start another; inspect current results.'; exit 1
fi
RUN_DIR="$ROOT_DIR/validation-results/monitor-launch-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$RUN_DIR"
# A guest inhibitor cannot prevent host/hypervisor suspension.
command -v systemd-inhibit > /dev/null
nohup systemd-inhibit --what=sleep:idle --mode=block \
 --why='VM A 100-UE trial resource capture' \
 python3 "$ROOT_DIR/scripts/collect-vma-trial.py" --duration "$DURATION" \
 > "$RUN_DIR/collector-console.log" 2>&1 < /dev/null &
PID=$!
echo "$PID" > "$RUN_DIR/launcher.pid"
chmod 644 "$RUN_DIR/collector-console.log" "$RUN_DIR/launcher.pid"
for attempt in $(seq 1 20); do
 if ! kill -0 "$PID" 2>/dev/null; then cat "$RUN_DIR/collector-console.log"; exit 1; fi
 if python3 - "$RUN_DIR/collector-console.log" <<'PY'
import csv,sys
from pathlib import Path
s=Path(sys.argv[1]).read_text()
lines=[x for x in s.splitlines() if x.startswith('COLLECTOR_READY ')]
if not lines:raise SystemExit(1)
p=Path(lines[-1].split('output=',1)[1])/'resources.csv'
if not p.exists():raise SystemExit(1)
with p.open() as f:rows=list(csv.DictReader(f))
first=[r for r in rows if r['sample']=='0']
if len(first)<12:raise SystemExit(1)
if any(r['status']!='ok' for r in first):raise SystemExit(2)
print('INITIAL_RESOURCE_SAMPLES_OK:',p.parent)
PY
 then
  cat "$RUN_DIR/collector-console.log"
  echo "VM_A_MONITOR_RUNNING: bounded duration ${DURATION}s; VM B may start the agreed trial now."
  echo "Launcher record: $RUN_DIR"
  echo 'Keep the physical host and VMware awake; guest inhibitor alone cannot guarantee that.'
  exit 0
 fi
 sleep 1
done
cat "$RUN_DIR/collector-console.log"
echo 'Could not verify first samples within 20s. Collector may still be running; inspect before starting load.'
exit 1
