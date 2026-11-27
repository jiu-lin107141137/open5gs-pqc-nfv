#!/usr/bin/env bash
# Confine the simulated QKDN (manager + 9 KMEs) to dedicated vCPUs on VM1.
#
# Why: the QKDN refills each link's key pool ~2400 s after the previous fill
# (key_ttl 3600 - delivery_window 300 - refresh_ahead 900). Each refill burst used
# 3.5-3.8 of VM1's 4 vCPUs for ~3-5 min (observed 2026-11-27 14:25 and 15:06:34-15:09:49),
# slowing every SBI hop 2-4x for whichever profile happened to be measured. Real QKD
# equipment does not share CPUs with the 5G core, so the simulator is isolated instead.
#
# Applies `docker update --cpuset-cpus` in place: container IDs, bundle mounts, PKI,
# state volumes and the gate-pinned QKDN provenance (config/deployment.json hashes) are
# unchanged; the setting persists across container/VM restarts. Core NFs stay unpinned.
# Re-run after any recreation of the QKDN containers.
#
# Usage (docker group or sudo): bash scripts/pin-qkdn-cpus.sh [CPUSET]   (default: last two CPUs)
set -euo pipefail
N=$(nproc)
CPUSET="${1:-$((N-2)),$((N-1))}"
[ "$N" -ge 6 ] || { echo "ERROR: need >=6 vCPUs so the core keeps >=4 (have $N)"; exit 1; }
NAMES=(qkd-perf-qkdn-manager-1 $(printf 'qkd-perf-qkdn-node-%s-1 ' a b c d e f g h i))
for c in "${NAMES[@]}"; do docker container inspect "$c" >/dev/null; done
docker update --cpuset-cpus "$CPUSET" "${NAMES[@]}" >/dev/null
for c in "${NAMES[@]}"; do
  got=$(docker inspect -f '{{.HostConfig.CpusetCpus}}' "$c")
  [ "$got" = "$CPUSET" ] || { echo "ERROR: $c cpuset=$got"; exit 1; }
  printf '%-26s cpuset=%s %s\n' "$c" "$got" "$(docker inspect -f '{{.State.Health.Status}}' "$c")"
done
echo "QKDN confined to CPUs $CPUSET of 0-$((N-1)); core NFs unpinned."
