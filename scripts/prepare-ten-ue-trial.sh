#!/usr/bin/env bash
# Authorized VM A preparation: preserve trial evidence, add missing test subscribers,
# verify teardown evidence, then recreate classical core. Never overwrite subscribers.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/prepare-ten-ue-trial.sh'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT_DIR/validation-results/ten-ue-preparation-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$OUT"
exec > >(tee "$OUT/report.txt") 2>&1
trap 'rc=$?; chmod -R a+rX "$OUT"; if [ "$rc" -ne 0 ]; then echo "STOPPED: $rc; report=$OUT; do not start multi-UE test."; fi' EXIT
for n in nrf amf smf ausf udm udr pcf nssf bsf upf; do
 docker logs --timestamps --since='2026-11-18T10:42:40Z' --until='2026-11-18T10:43:44Z' "$n" > "$OUT/$n-trial.log" 2>&1
 docker inspect "$n" --format '{{.Name}} image={{.Image}} running={{.State.Running}}' >> "$OUT/runtime.txt"
 if [ "$n" != upf ]; then
  docker inspect "$n" --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^OGS_TLS_PROFILE=' >> "$OUT/runtime.txt" || true
 fi
done
echo 'Saved VM B trial evidence: 2026-11-18 UTC 10:42:40–10:43:43 (inclusive final second)'
python3 - "$OUT" <<'PY'
import re,sys
from pathlib import Path
p=Path(sys.argv[1]);clean=lambda s:re.sub(r'\x1b\[[0-9;]*m','',s)
a=clean((p/'amf-trial.log').read_text());s=clean((p/'smf-trial.log').read_text())
assert 'Registration request' in a and 'Registration complete' in a, 'Trial registration evidence missing'
assert 'imsi-001011234567891' in a and 'imsi-001011234567891' in s, 'Trial IMSI evidence missing'
for name in ['amf','smf']:
 text=clean((p/(name+'-trial.log')).read_text())
 for line in text.splitlines():
  if any(x in line for x in ['Registration request','Registration complete','Removed Session','UE SUPI','Handshake completed']):print(name,line)
print('Trial evidence retained; detailed per-round comparison uses VM B CSV/UTC timestamps.')
PY
# Copy the checked-in provisioning tool; it only adds explicitly requested records.
docker cp "$ROOT_DIR/open5gs-pqc-mldsa-src/misc/db/open5gs-dbctl" db:/tmp/open5gs-dbctl
python3 - "$OUT" <<'PY'
import json,subprocess,sys,re
from pathlib import Path
out=Path(sys.argv[1])
# Use the full 00101-prefixed IMSI range while preserving all leading zeroes.
imsis=[str(1011234567891+i).zfill(15) for i in range(10)]
assert imsis[0]=='001011234567891' and imsis[-1]=='001011234567900'
zero='0'*32
query='JSON.stringify(db.subscribers.find({imsi:{$in:'+json.dumps(imsis)+'}}).toArray())'
def run(args):return subprocess.check_output(args,text=True)
def records():return json.loads(run(['docker','exec','db','mongosh','--quiet','open5gs','--eval',query]))
def validate(d):
 sec=d.get('security',{})
 assert sec.get('k')==zero and sec.get('opc')==zero and sec.get('amf')=='8000', 'Existing auth parameters mismatch: '+d['imsi']
 assert sec.get('op') is None, 'Existing OP/OPc configuration mismatch: '+d['imsi']
 assert any(x.get('sst')==1 and x.get('sd')=='000001' and any(y.get('name')=='internet' for y in x.get('session',[])) for x in d.get('slice',[])), 'Existing slice/DNN mismatch: '+d['imsi']
existing={}
for d in records():
 assert d['imsi'] not in existing, 'Duplicate subscription: '+d['imsi']
 validate(d);existing[d['imsi']]=d
assert imsis[0] in existing, 'Expected original single-UE subscription missing'
for imsi in imsis:
 if imsi in existing:
  print('PRESERVED existing subscription (SQN unchanged):',imsi)
 else:
  run(['docker','exec','db','bash','/tmp/open5gs-dbctl','add_ue_with_slice',imsi,zero,zero,'internet','1','000001'])
  print('ADDED subscription:',imsi)
verified=records()
assert len(verified)==10 and {d['imsi'] for d in verified}==set(imsis), 'Final subscription set mismatch'
for d in verified:validate(d)
(out/'imsis.txt').write_text('\n'.join(imsis)+'\n')
(out/'subscription-summary.json').write_text(json.dumps({'imsis':imsis,'sst':1,'sd':'000001','dnn':'internet','auth_parameters_verified':True,'existing_records_not_updated':True},indent=2))
print('SUBSCRIPTIONS_VERIFIED: 10 unique IMSIs, matching test parameters')
# Log-derived baseline, explicitly not an authoritative live metrics API.
for name,label in [('amf','gNB-UEs'),('amf','AMF-Sessions'),('smf','SMF-Sessions'),('upf','UPF-sessions')]:
 text=subprocess.check_output(['docker','logs','--tail=3000',name],stderr=subprocess.STDOUT,text=True)
 text=re.sub(r'\x1b\[[0-9;]*m','',text)
 vals=re.findall(r'Number of '+re.escape(label)+r' is now (\d+)',text,re.I)
 assert vals, 'No cleanup counter evidence: '+name+'/'+label
 print('Last logged cleanup counter:',name,label,vals[-1])
 assert vals[-1]=='0', 'Cleanup incomplete: '+name+'/'+label+'; do not rebuild yet'
PY
bash "$ROOT_DIR/scripts/prepare-cross-vm-core.sh" classical
printf '\nTEN_UE_CLASSICAL_TRIAL_READY\nActual IMSI list: %s/imsis.txt\n' "$OUT"
