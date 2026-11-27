#!/usr/bin/env bash
# VM2 (VM B role): create the UE Docker network and the gNB container(s) that
# scripts/run-latency-experiment.py expects. The original VM B created these by
# hand; this reproduces them from the tracked configs (docs/LATENCY-EXPERIMENT-TOOL.md
# sections 13-15). Creates only; never starts gNB/UE (the runner starts/stops them).
# Refuses to touch existing objects whose definition differs.
#
#   UE network : ueransim-vmb, 10.200.0.0/24, gateway 10.200.0.1, bridge br-ueransim
#                (pass --ue-bridge br-ueransim to the runner)
#   gNB        : gnb-ctrl-on  (primary formal series; UERANSIM_SCTP_NODELAY=1)
#                gnb-ctrl-off (control arm, trial only; UERANSIM_SCTP_NODELAY=0) with --with-ctrl-off
#   config     : docker-open5gs/configs/vmb/gnb-vmb.yaml mounted read-only
#
# Usage (docker group or sudo): bash scripts/setup-vmb-ueransim.sh [--with-ctrl-off]
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GNB_IMAGE=ueransim-gnb:v3.2.7-sctpctrl
GNB_CONFIG="$ROOT_DIR/docker-open5gs/configs/vmb/gnb-vmb.yaml"
NET=ueransim-vmb; SUBNET=10.200.0.0/24; GATEWAY=10.200.0.1; BRIDGE=br-ueransim

docker image inspect "$GNB_IMAGE" >/dev/null || { echo "ERROR: $GNB_IMAGE not built"; exit 1; }
[ -f "$GNB_CONFIG" ] || { echo "ERROR: $GNB_CONFIG missing"; exit 1; }

if docker network inspect "$NET" >/dev/null 2>&1; then
  got=$(docker network inspect "$NET" -f '{{(index .IPAM.Config 0).Subnet}} {{(index .IPAM.Config 0).Gateway}} {{index .Options "com.docker.network.bridge.name"}}')
  [ "$got" = "$SUBNET $GATEWAY $BRIDGE" ] || { echo "ERROR: $NET exists as '$got'"; exit 1; }
  echo "network $NET already present ($got)"
else
  docker network create --driver bridge --subnet "$SUBNET" --gateway "$GATEWAY" \
    -o com.docker.network.bridge.name="$BRIDGE" "$NET"
fi

create_gnb() {
  local name=$1 nodelay=$2
  if docker container inspect "$name" >/dev/null 2>&1; then
    local img env mode
    img=$(docker inspect -f '{{.Config.Image}}' "$name")
    env=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$name" | grep '^UERANSIM_SCTP_NODELAY=' || true)
    mode=$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$name")
    [ "$img $env $mode" = "$GNB_IMAGE UERANSIM_SCTP_NODELAY=$nodelay host" ] \
      || { echo "ERROR: $name exists with different definition: $img $env $mode"; exit 1; }
    echo "container $name already present"
    return
  fi
  docker create --name "$name" --network host --restart no \
    -e UERANSIM_SCTP_NODELAY="$nodelay" \
    -v "$GNB_CONFIG:/UERANSIM/config/gnb.yaml:ro" \
    "$GNB_IMAGE" -c /UERANSIM/config/gnb.yaml >/dev/null
  echo "created $name (UERANSIM_SCTP_NODELAY=$nodelay)"
}
create_gnb gnb-ctrl-on 1
[ "${1:-}" = "--with-ctrl-off" ] && create_gnb gnb-ctrl-off 0

echo "--- summary"
docker network inspect "$NET" -f '{{.Name}} {{(index .IPAM.Config 0).Subnet}} gw={{(index .IPAM.Config 0).Gateway}} bridge={{index .Options "com.docker.network.bridge.name"}}'
ip -br addr show "$BRIDGE" || true
docker ps -a --filter name='^gnb-' --format '{{.Names}}\t{{.Status}}\t{{.Image}}'
sha256sum "$GNB_CONFIG"
echo "Runner: --ue-network $NET --ue-bridge $BRIDGE --ue-bridge-ip $GATEWAY"
