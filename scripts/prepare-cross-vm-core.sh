#!/usr/bin/env bash
# VM A only: prepare selected TLS core without starting a local gNB/UE.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/prepare-cross-vm-core.sh'; exit 1; }
PROFILE="${1:-pqc}"
case "$PROFILE" in
 pqc|classical) ;;
 *) echo 'Expected profile: pqc or classical'; exit 1 ;;
esac
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Validate the currently agreed VM A external IP before interrupting runtime.
ip -4 addr show dev ens33 | grep -q 'inet 192.168.203.131/' || { echo 'VM A address changed; coordinate with VM B first'; exit 1; }
python3 - "$ROOT_DIR/docker-open5gs/.env" <<'PY'
import sys
from pathlib import Path
v={}
for line in Path(sys.argv[1]).read_text().splitlines():
 if '=' in line and not line.lstrip().startswith('#'):
  k,x=line.split('=',1);v[k.strip()]=x.strip()
assert v.get('DOCKER_HOST_IP')=='192.168.203.131', 'DOCKER_HOST_IP must match VM A address'
PY
bash "$ROOT_DIR/scripts/restart-classical-core.sh" "$PROFILE"
# Verify published port definitions and advertised name after recreation.
python3 - <<'PY'
import json,subprocess
for name,port in [('amf','38412/sctp'),('upf','2152/udp')]:
 c=json.loads(subprocess.check_output(['docker','inspect',name],text=True))[0]
 assert c['State']['Running'], name+' not running'
 assert any(x['HostPort']==port.split('/')[0] and x['HostIp'] in ('0.0.0.0','192.168.203.131','') for x in c['HostConfig']['PortBindings'].get(port,[])), name+' missing host port'
for n in ('ue','gnb'):
 p=subprocess.run(['docker','inspect',n],capture_output=True,text=True)
 if p.returncode==0: assert not json.loads(p.stdout)[0]['State']['Running'], 'local simulator must stay stopped'
r=subprocess.check_output(['docker','exec','upf','getent','ahostsv4','docker-host.external-ip'],text=True)
assert r.split()[0]=='192.168.203.131', 'unexpected UPF advertised hostname resolution'
print('Published AMF/UPF ports and UPF advertised hostname checked')
PY
bash "$ROOT_DIR/scripts/diagnose-cross-vm-core.sh"
printf 'VM_A_%s_CORE_PREPARED_FOR_VM_B\n' "${PROFILE^^}"
echo 'VM B may now retest SCTP 192.168.203.131:38412; external SCTP/GTP-U still requires live verification.'
