#!/usr/bin/env bash
# Start emulation only after the clean classical core is ready.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/start-single-ue.sh'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR/docker-open5gs"
REPORT_DIR="$ROOT_DIR/validation-results/single-ue-fixed-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$REPORT_DIR"
exec > >(tee "$REPORT_DIR/report.txt") 2>&1
capture() {
 rc=$?
 for n in gnb ue amf; do
  if docker inspect "$n" > /dev/null 2>&1; then docker logs --tail=250 "$n" > "$REPORT_DIR/$n.log" 2>&1 || true; fi
 done
 chmod -R a+rX "$REPORT_DIR"
 if [ "$rc" -ne 0 ]; then echo "STOPPED: $rc; report=$REPORT_DIR; do not run periodic tests."; fi
}
trap capture EXIT
for n in db nrf amf smf ausf udm udr pcf nssf bsf upf; do
 [ "$(docker inspect -f '{{.State.Running}}' "$n")" = true ] || { echo "$n not running"; exit 1; }
done
[ "$(LC_ALL=C nmcli -g GENERAL.NM-MANAGED device show br-ogs)" = no ] || { echo 'br-ogs still managed'; exit 1; }
for n in gnb ue; do
 if docker inspect "$n" > /dev/null 2>&1; then echo "Container $n already exists; inspect before retrying. No containers removed."; exit 1; fi
done
docker image inspect ghcr.io/borjis131/gnb:v3.2.7 ueransim-ue:v3.2.7-rereg-fix > /dev/null
count=$(docker exec db mongosh --quiet open5gs --eval 'db.subscribers.countDocuments({imsi:"001011234567891"})')
[ "$count" = 1 ] || { echo "Expected exactly one test subscription, got $count"; exit 1; }
docker run -d --name gnb --network open5gs --network-alias gnb.ueransim.org \
 -v "$PWD/configs/internal/ueransim/gnb.yaml:/UERANSIM/config/gnb.yaml:ro" \
 ghcr.io/borjis131/gnb:v3.2.7 -c /UERANSIM/config/gnb.yaml
ready=no
for attempt in $(seq 1 30); do
 [ "$(docker inspect -f '{{.State.Running}}' gnb)" = true ] || break
 if docker logs gnb 2>&1 | grep -q 'NG Setup procedure is successful'; then ready=yes; break; fi
 sleep 1
done
[ "$ready" = yes ] || { docker logs --tail=60 gnb; exit 1; }
echo 'GNB_NG_SETUP_PASSED'
# Explicit DNS check before launching the UE binary.
docker run --rm --network open5gs --entrypoint getent \
 ueransim-ue:v3.2.7-rereg-fix ahostsv4 gnb.ueransim.org
docker run -d --name ue --network open5gs --network-alias ue.ueransim.org \
 --cap-add NET_ADMIN --device /dev/net/tun \
 -v "$PWD/configs/internal/ueransim/ue.yaml:/UERANSIM/config/ue.yaml:ro" \
 ueransim-ue:v3.2.7-rereg-fix -c /UERANSIM/config/ue.yaml
ready=no
for attempt in $(seq 1 60); do
 [ "$(docker inspect -f '{{.State.Running}}' ue)" = true ] || break
 if docker logs ue 2>&1 | grep -q 'PDU Session establishment is successful'; then ready=yes; break; fi
 sleep 1
done
[ "$ready" = yes ] || { docker logs --tail=100 ue; exit 1; }
docker exec ue /UERANSIM/nr-cli imsi-001011234567891 -e status | tee "$REPORT_DIR/ue-status.txt"
docker exec ue /UERANSIM/nr-cli imsi-001011234567891 -e ps-list | tee "$REPORT_DIR/ue-sessions.txt"
grep -q 'RM-REGISTERED' "$REPORT_DIR/ue-status.txt"
grep -q 'PS-ACTIVE' "$REPORT_DIR/ue-sessions.txt"
printf '\nSINGLE_UE_READY\nReport: %s\nNo periodic deregistration tests were started.\n' "$REPORT_DIR"
