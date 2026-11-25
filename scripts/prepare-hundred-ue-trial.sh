#!/usr/bin/env bash
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/prepare-hundred-ue-trial.sh'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT_DIR/validation-results/hundred-ue-preparation-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$OUT"
exec > >(tee "$OUT/report.txt") 2>&1
trap 'rc=$?; chmod -R a+rX "$OUT"; if [ "$rc" -ne 0 ]; then echo "STOPPED: $rc; report=$OUT; do not start load."; fi' EXIT
# Save previous trial evidence and confirm log-derived cleanup before insertion/recreation.
for n in amf smf upf; do docker logs --timestamps --tail=10000 "$n" > "$OUT/before-$n.log" 2>&1; done
python3 - "$OUT" <<'PY'
from pathlib import Path
import re,sys
p=Path(sys.argv[1])
for n,label in [('amf','gNB-UEs'),('amf','AMF-Sessions'),('smf','SMF-Sessions'),('upf','UPF-sessions')]:
 s=re.sub(r'\x1b\[[0-9;]*m','',(p/('before-'+n+'.log')).read_text())
 vals=re.findall('Number of '+re.escape(label)+r' is now (\d+)',s,re.I)
 assert vals and vals[-1]=='0', 'Previous trial not shown clean in latest counter: '+n+'/'+label
 print('Last logged baseline',n,label,vals[-1])
PY
docker cp "$ROOT_DIR/open5gs-pqc-mldsa-src/misc/db/open5gs-dbctl" db:/tmp/open5gs-dbctl
python3 "$ROOT_DIR/scripts/provision-test-subscribers.py" "$OUT" 100
printf '\nCapacity configuration (not a throughput guarantee):\n'
grep -nE 'define MAX_NUM_OF_UE|pool.sess =' "$ROOT_DIR/open5gs-pqc-mldsa-src/lib/app/ogs-config.c"
grep -n 'define OGS_MAX_NUM_OF_SESS' "$ROOT_DIR/open5gs-pqc-mldsa-src/lib/proto/types.h"
grep -n 'subnet:' "$ROOT_DIR/docker-open5gs/configs/basic/smf.yaml" "$ROOT_DIR/docker-open5gs/configs/basic/upf.yaml"
bash "$ROOT_DIR/scripts/prepare-cross-vm-core.sh" classical
printf '\nHUNDRED_UE_CLASSICAL_CORE_READY\nEvidence and IMSI list: %s\nResource collector must be started before VM B load.\n' "$OUT"
