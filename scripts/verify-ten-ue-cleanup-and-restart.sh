#!/usr/bin/env bash
# Preserve trial evidence and check session pairing before recreating the core.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/verify-ten-ue-cleanup-and-restart.sh'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT_DIR/validation-results/ten-ue-cleanup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$OUT"
exec > >(tee "$OUT/report.txt") 2>&1
trap 'rc=$?; chmod -R a+rX "$OUT"; if [ "$rc" -ne 0 ]; then echo "STOPPED: $rc; inspect $OUT; readiness not established."; fi' EXIT
for n in nrf amf smf ausf udm udr pcf nssf bsf upf; do
 docker logs --timestamps --since='2026-11-18T11:06:14Z' --until='2026-11-18T11:07:33Z' "$n" > "$OUT/$n-window.log" 2>&1
 docker logs --tail=3000 "$n" > "$OUT/$n-latest.log" 2>&1
done
python3 - "$OUT" <<'PY'
from pathlib import Path
from collections import Counter
import csv,json,re,sys
p=Path(sys.argv[1])
def text(n,suffix='window'):
 return re.sub(r'\x1b\[[0-9;]*m','',(p/(n+'-'+suffix+'.log')).read_text())
allowed={str(1011234567891+i).zfill(15) for i in range(10)}
s=text('smf')
created=Counter(re.findall(r'UE SUPI\[imsi-(\d+)\] DNN\[internet\] IPv4\[([^\]]+)\]',s))
removed=Counter(re.findall(r'Removed Session: UE IMSI:\[imsi-(\d+)\] DNN:\[internet:\d+\] IPv4:\[([^\]]+)\]',s))
print('Requested run: 2026-11-18 UTC 11:06:19–11:07:23; evidence padded by 5s before/10s after.')
print('SMF allocation records:',sum(created.values()),'release records:',sum(removed.values()))
print('IMSI/IP pairs below are SMF log-derived lifecycle evidence, not direct allocator introspection.')
rows=[]
for imsi,ip in sorted(set(created)|set(removed)):
 a,b=created[(imsi,ip)],removed[(imsi,ip)]
 rows.append({'imsi':imsi,'ipv4':ip,'created':a,'removed':b,'balanced':a==b})
 print(imsi,ip,'created=',a,'removed=',b)
with (p/'session-ip-pairs.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=['imsi','ipv4','created','removed','balanced']);w.writeheader();w.writerows(rows)
summary={'requested_utc':['2026-11-18T11:06:19Z','2026-11-18T11:07:23Z'],
 'created':sum(created.values()),'removed':sum(removed.values()),
 'unmatched_creations':[list(k)+[v] for k,v in (created-removed).items()],
 'unmatched_removals':[list(k)+[v] for k,v in (removed-created).items()]}
(p/'summary.json').write_text(json.dumps(summary,indent=2))
assert created and created==removed,'SMF IMSI/IP creation/release mismatch; inspect before rebuilding'
assert sum(created.values())==59,'Session count differs from VM B reported 59; reconcile before rebuilding'
assert {imsi for imsi,ip in created}==allowed,'Unexpected or missing trial IMSIs'
for n,label in [('amf','gNB-UEs'),('amf','AMF-Sessions'),('smf','SMF-Sessions'),('upf','UPF-sessions')]:
 vals=re.findall(r'Number of '+re.escape(label)+r' is now (\d+)',text(n,'latest'),re.I)
 assert vals,'Missing cleanup counter: '+n+'/'+label
 print('Last logged counter:',n,label,vals[-1])
 assert vals[-1]=='0','Nonzero last logged counter: '+n+'/'+label
print('SESSION_CLEANUP_LOG_CHECK_PASSED: 59 paired SMF allocation/release records and zero final logged counters.')
print('IP release is supported by SMF removal path and balanced logs; address reuse/allocator leaks are not independently proven by these logs.')
PY
bash "$ROOT_DIR/scripts/prepare-cross-vm-core.sh" classical
printf '\nTEN_UE_RETRY_CLASSICAL_CORE_READY\nEvidence: %s\n' "$OUT"
