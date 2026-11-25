#!/usr/bin/env bash
# Recreate only this project's runtime; preserve images, PKI and named DB volumes.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/restart-classical-core.sh'; exit 1; }
PROFILE="${1:-classical}"
case "$PROFILE" in
 classical) TLS_GROUP=X25519; TLS_SIGNATURE=rsa_pss_rsae_sha256 ;;
 pqc) TLS_GROUP=X25519MLKEM768; TLS_SIGNATURE=mldsa65 ;;
 *) echo 'Expected profile: classical or pqc'; exit 1 ;;
esac
export RESTART_TLS_PROFILE="$PROFILE"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR/docker-open5gs"
REPORT_DIR="$ROOT_DIR/validation-results/clean-restart-${PROFILE}-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$REPORT_DIR"
exec > >(tee "$REPORT_DIR/report.txt") 2>&1
trap 'rc=$?; chmod -R a+rX "$REPORT_DIR"; if [ "$rc" -ne 0 ]; then echo "STOPPED: exit=$rc; inspect $REPORT_DIR; do not start UE."; fi' EXIT
C=(docker compose --env-file .env
 -f compose-files/basic/docker-compose.yaml
 -f compose-files/basic/docker-compose.tls.yaml
 -f compose-files/basic/docker-compose.tls13.yaml
 -f compose-files/basic/docker-compose.pqc-mldsa.yaml
 -f compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml
 -f "compose-files/basic/docker-compose.perf-${PROFILE}.yaml")
"${C[@]}" config --quiet
for iface in br-ogs docker0; do
 if [ -d "/sys/class/net/$iface" ]; then
  [ "$(LC_ALL=C nmcli -g GENERAL.NM-MANAGED device show "$iface")" = no ] || { echo "$iface still managed"; exit 1; }
 fi
done
# Refuse to operate on unexpected containers, endpoints or database storage.
"${C[@]}" config --format json | python3 -c '
import json,os,subprocess,sys
c=json.load(sys.stdin); project=c["name"]
def inspect(kind,name):
 p=subprocess.run(["docker",kind,"inspect",name],capture_output=True,text=True)
 return json.loads(p.stdout)[0] if p.returncode==0 else None
core="db nrf amf smf ausf udm udr pcf nssf bsf upf".split()
for n in core:
 x=inspect("container",n)
 if x:
  labels=x["Config"].get("Labels") or {}
  assert labels.get("com.docker.compose.project")==project, (n,"unexpected project")
  assert labels.get("com.docker.compose.service")==n, (n,"unexpected service")
for n, image in {"gnb":"ghcr.io/borjis131/gnb:v3.2.7","ue":"ueransim-ue:v3.2.7-rereg-fix","ue-before-rereg-fix":"ghcr.io/borjis131/ue:v3.2.7"}.items():
 x=inspect("container",n)
 if x: assert x["Config"]["Image"]==image, (n,"unexpected image")
x=inspect("container","db")
if x:
 for dest,name in {"/data/db":"open5gs_db_data","/data/configdb":"open5gs_db_config"}.items():
  assert any(m["Destination"]==dest and m["Type"]=="volume" and m.get("Name")==name for m in x["Mounts"]), "unexpected DB mounts"
for n in ("open5gs_db_data","open5gs_db_config"):
 assert inspect("volume",n), "missing database volume: "+n
net=inspect("network","open5gs")
if net:
 allowed=set(core+["ue","ue-before-rereg-fix","gnb"])
 assert all(x["Name"] in allowed for x in net.get("Containers",{}).values()), "unknown network endpoints"
for n in "nrf amf smf ausf udm udr pcf nssf bsf".split():
 s=c["services"][n]
 assert s["environment"]["OGS_TLS_PROFILE"]==os.environ["RESTART_TLS_PROFILE"]
 assert inspect("image",s["image"]), "missing image: "+s["image"]
 for v in s.get("volumes",[]):
  if v["target"]=="/etc/open5gs/tls":
   assert v["read_only"], "certificate mount must be read-only"
   for filename in ("ca.crt",n+".crt",n+".key"):
    assert os.path.isfile(os.path.join(v["source"],filename)), "missing certificate: "+filename
print("PREFLIGHT PASSED: project ownership, endpoints, volumes, profiles and images")
'
# Preserve old runtime evidence before removing known containers.
for n in db nrf amf smf ausf udm udr pcf nssf bsf upf gnb ue ue-before-rereg-fix; do
 if docker container inspect "$n" > /dev/null 2>&1; then
  docker logs --tail=300 "$n" > "$REPORT_DIR/before-$n.log" 2>&1 || true
  docker inspect "$n" --format '{{.Name}} image={{.Image}} configured={{.Config.Image}}' >> "$REPORT_DIR/image-ids.txt"
 fi
done
for n in ue gnb ue-before-rereg-fix; do
 if docker container inspect "$n" > /dev/null 2>&1; then
  docker stop "$n"
  docker rm "$n"
 fi
done
"${C[@]}" down
# No -v, --rmi, prune or forced removal of unknown endpoints.
for n in open5gs_db_data open5gs_db_config; do docker volume inspect "$n" --format '{{.Name}} preserved'; done
"${C[@]}" up -d --no-build db
ready=no
for attempt in $(seq 1 30); do
 if docker exec db mongosh --quiet --eval 'quit(db.adminCommand({ping:1}).ok === 1 ? 0 : 1)' > /dev/null 2>&1; then ready=yes; break; fi
 sleep 1
done
[ "$ready" = yes ] || { "${C[@]}" logs --tail=60 db; exit 1; }
echo 'DB ping passed'
"${C[@]}" up -d --no-build --no-deps nrf
# Test the selected listener with its matching trusted CA.
CERT_DIR=$("${C[@]}" config --format json | python3 -c 'import json,sys; s=json.load(sys.stdin)["services"]["nrf"]; print(next(v["source"] for v in s["volumes"] if v["target"]=="/etc/open5gs/tls"))')
ready=no
for attempt in $(seq 1 10); do
 # -brief diagnostics use stderr. stdout can contain decrypted HTTP/2 SETTINGS;
 # merging them can prefix a diagnostic line and break strict verification.
 if timeout 10s docker run --rm --network open5gs \
  -e OPENSSL_CONF=/etc/ssl/openssl.cnf -v "$CERT_DIR:/certs:ro" \
  open5gs-pqc-deps:openssl35 /opt/openssl-pqc/bin/openssl s_client \
  -connect nrf.open5gs.org:443 -servername nrf.open5gs.org \
  -CAfile /certs/ca.crt -verify_hostname nrf.open5gs.org -verify_return_error \
  -tls1_3 -groups "$TLS_GROUP" -sigalgs "$TLS_SIGNATURE" -brief \
  < /dev/null > "$REPORT_DIR/nrf-application.bin" 2> "$REPORT_DIR/nrf-handshake.txt"; then ready=yes; break; fi
 sleep 1
done
cat "$REPORT_DIR/nrf-handshake.txt"
[ "$ready" = yes ] || { "${C[@]}" logs --tail=60 nrf; exit 1; }
"${C[@]}" up -d --no-build --no-deps amf smf ausf udm udr pcf nssf bsf upf
registered=no
for attempt in $(seq 1 30); do
 count=$(docker logs nrf 2>&1 | sed -n 's/.*\[\([^][]*\)\] NF registered \[Heartbeat:.*/\1/p' | sort -u | wc -l)
 if [ "$count" -eq 8 ]; then registered=yes; break; fi
 sleep 1
done
"${C[@]}" ps -a
"${C[@]}" logs --no-color --tail=100 > "$REPORT_DIR/core.log" 2>&1
[ "$registered" = yes ] || { echo "Expected 8 NF registrations, found $count"; exit 1; }
for n in db nrf amf smf ausf udm udr pcf nssf bsf upf; do
 [ "$(docker inspect -f '{{.State.Running}}' "$n")" = true ] || { echo "$n not running"; exit 1; }
done
ip -br addr show br-ogs
bridge link show master br-ogs
printf '\n%s_CORE_READY\nReport: %s\ngNB and UE are not started yet.\n' "${PROFILE^^}" "$REPORT_DIR"
