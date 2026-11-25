#!/usr/bin/env bash
# Phase 2 only: exclude the two Docker bridges from NetworkManager.
# Does not stop/delete containers or networks, or modify database volumes.
set -euo pipefail
if [ "$(id -u)" -ne 0 ]; then
    echo 'Run with sudo bash scripts/prepare-restart-network.sh' >&2
    exit 1
fi
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPORT_DIR="$ROOT_DIR/validation-results/restart-network"
mkdir -p "$REPORT_DIR"
REPORT="$REPORT_DIR/report.txt"
exec > >(tee "$REPORT") 2>&1
trap 'rc=$?; chmod 644 "$REPORT"; if [ "$rc" -ne 0 ]; then echo "Stopped with error $rc; no container cleanup performed."; fi' EXIT
TARGET=/etc/NetworkManager/conf.d/99-open5gs-docker-unmanaged.conf
STAMP=$(date +%Y%m%d-%H%M%S)
printf 'Phase 2 network preparation: %s\n' "$(date -Iseconds)"
command -v nmcli
command -v NetworkManager
if [ -e "$TARGET" ]; then
    cp -a "$TARGET" "$TARGET.backup-$STAMP"
    echo "Previous config backed up: $TARGET.backup-$STAMP"
fi
install -d -m 755 /etc/NetworkManager/conf.d
cat > "$TARGET" <<'CONFIG'
[device-open5gs-docker]
match-device=interface-name:br-ogs;interface-name:docker0
managed=0
CONFIG
chmod 644 "$TARGET"
NetworkManager --print-config | sed -n '/^\[device-open5gs-docker\]/,/^$/p'
nmcli general reload
for iface in br-ogs docker0; do
    if [ -d "/sys/class/net/$iface" ]; then
        nmcli device set "$iface" managed no
    fi
done
nmcli -f DEVICE,TYPE,STATE device status
for iface in br-ogs docker0; do
    if [ -d "/sys/class/net/$iface" ]; then
        managed=$(LC_ALL=C nmcli -g GENERAL.NM-MANAGED device show "$iface")
        printf '%s NM-MANAGED=%s\n' "$iface" "$managed"
        [ "$managed" = no ] || { echo 'Unmanaged verification failed'; exit 1; }
    fi
done
printf '\nDocker state (read only):\n'
docker ps -a
printf '\nNamed database volumes:\n'
docker volume inspect open5gs_db_data open5gs_db_config --format '{{.Name}} {{.Mountpoint}}'
printf '\nBridge state after NM exclusion (restoration is a later phase):\n'
ip -br addr show br-ogs
ip -br addr show docker0
printf '\nPHASE_2_COMPLETE\nNo containers/networks/volumes/images were removed.\n'
