#!/usr/bin/env bash
# Read-only VM A checks before cross-VM gNB/UE attachment.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/diagnose-cross-vm-core.sh'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT_DIR/validation-results/cross-vm-core-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$OUT"
exec > >(tee "$OUT/report.txt") 2>&1
trap 'chmod -R a+rX "$OUT"' EXIT
printf 'VM A read-only diagnostics: %s\n' "$(date -Iseconds)"
ip -4 -br addr
ip route get 192.168.203.130
ping -c 4 -W 2 192.168.203.130 || true
nmcli -f DEVICE,TYPE,STATE device status
bridge link show master br-ogs || true
docker ps -a
for name in nrf amf upf smf ue gnb; do
 if docker container inspect "$name" > /dev/null 2>&1; then
  docker inspect "$name" --format '{{.Name}} running={{.State.Running}} exit={{.State.ExitCode}} image={{.Image}} ports={{json .HostConfig.PortBindings}} extra_hosts={{json .HostConfig.ExtraHosts}}'
  docker inspect "$name" --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^OGS_TLS_PROFILE=' || true
  docker logs --tail=60 "$name" > "$OUT/$name.log" 2>&1 || true
 fi
done
for name in amf upf; do
 if [ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || true)" = true ]; then
  pid=$(docker inspect -f '{{.State.Pid}}' "$name")
  echo "=== $name namespace listeners and route ==="
  nsenter -t "$pid" -n ss -lnp -A sctp || true
  nsenter -t "$pid" -n ss -lunp || true
  nsenter -t "$pid" -n ip route get 192.168.203.130 || true
 fi
done
if [ "$(docker inspect -f '{{.State.Running}}' upf 2>/dev/null || true)" = true ]; then
 echo 'UPF advertised hostname resolution:'
 docker exec upf getent ahostsv4 docker-host.external-ip || true
fi
docker image inspect ueransim-ue:v3.2.7-rereg-fix --format 'VM A UE image ID: {{.Id}}' || true
echo 'Firewall state (read only):'
ufw status verbose || true
iptables -S FORWARD || true
iptables -S DOCKER-USER || true
iptables -S DOCKER || true
printf '\nCROSS_VM_DIAGNOSTICS_COMPLETE\nReport: %s\nNo services or firewall settings changed.\n' "$OUT"
