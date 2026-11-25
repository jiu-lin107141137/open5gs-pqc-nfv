#!/usr/bin/env bash
# Verify historical cleanup before destroying old runtime evidence.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run this script with sudo bash'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT_DIR/validation-results/trial-cleanup-20261118-$(date +%H%M%S)"
mkdir -p "$OUT"
exec > >(tee "$OUT/report.txt") 2>&1
trap 'rc=$?; chmod -R a+rX "$OUT"; if [ "$rc" -ne 0 ]; then echo "STOPPED: $rc; inspect $OUT; no readiness claim."; fi' EXIT
for n in amf smf upf; do
 docker logs --timestamps --since='2026-11-18T10:27:18Z' --until='2026-11-18T10:27:35Z' "$n" > "$OUT/$n-window.log" 2>&1
 docker logs --tail=3000 "$n" > "$OUT/$n-tail.log" 2>&1
done
python3 - "$OUT" <<'PY'
import datetime,re,sys
from pathlib import Path
def timestamp(value):
 # Python 3.10 accepts microseconds, while Docker emits nanoseconds.
 value=value.replace('Z','+00:00')
 value=re.sub(r'\.(\d+)(?=[+-]\d{2}:\d{2}$)',
              lambda m: '.'+(m.group(1)+'000000')[:6], value)
 return datetime.datetime.fromisoformat(value)
p=Path(sys.argv[1]);start=timestamp('2026-11-18T10:27:23.4Z');end=timestamp('2026-11-18T10:27:24.3Z')
def clean(s):return re.sub(r'\x1b\[[0-9;]*m','',s)
def evidence(n,needle):
 found=[]
 for line in clean((p/(n+'-window.log')).read_text()).splitlines():
  if needle not in line:continue
  try:t=timestamp(line.split()[0])
  except ValueError:continue
  if start<=t<=end:found.append(line)
 return found
req=evidence('amf','[imsi-001011234567891] Deregistration request')
removed=evidence('smf','Removed Session: UE IMSI:[imsi-001011234567891]')
print('Requested window: 2026-11-18 UTC 10:27:23.4–10:27:24.3 (Docker timestamps)')
for line in req+removed:print(line)
assert req, 'No matching AMF deregistration request in exact window; inspect padded logs before rebuilding'
assert removed, 'No matching SMF session release in exact window; inspect padded logs before rebuilding'
switch='Switch-Off' in clean((p/'amf-window.log').read_text())
print('Switch-Off flag explicitly visible in AMF log:',switch)
if not switch:print('AMF info logs confirm deregistration, not its switch-off bit; VM B command/log or pcap is needed for that distinction.')
for n,label in [('amf','gNB-UEs'),('amf','AMF-Sessions'),('smf','SMF-Sessions'),('upf','UPF-sessions')]:
 s=clean((p/(n+'-tail.log')).read_text())
 values=re.findall(r'Number of '+re.escape(label)+r' is now (\d+)',s,re.I)
 assert values, 'No counter evidence for '+n
 print(n,'last logged',label,values[-1], '(log-derived, not live metrics)')
 assert values[-1]=='0', n+' has non-zero last logged cleanup counter'
print('AMF UE context count is not used as a registered-UE gauge; context retention can outlive access/session release.')
print('CLEANUP_LOG_EVIDENCE_PASSED')
PY
bash "$ROOT_DIR/scripts/prepare-cross-vm-core.sh" classical
printf '\nCLASSICAL_TRIAL_CORE_READY\nCleanup evidence: %s\n' "$OUT"
