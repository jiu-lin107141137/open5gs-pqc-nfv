#!/usr/bin/env bash
# Read-only historical evidence for the first VM B attachment.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo 'Run with sudo bash scripts/capture-cross-vm-attach.sh'; exit 1; }
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT_DIR/validation-results/vma-cross-vm-attach-20261117-$(date +%H%M%S)"
mkdir -p "$OUT"
exec > >(tee "$OUT/report.txt") 2>&1
trap 'chmod -R a+rX "$OUT"' EXIT
echo 'Historical VM B attachment window: 2026-11-17 22:09:40–22:11:00 Asia/Taipei'
for n in nrf amf smf ausf udm udr pcf nssf bsf upf; do
 docker logs --since='2026-11-17T22:09:40+08:00' --until='2026-11-17T22:11:00+08:00' "$n" > "$OUT/$n.log" 2>&1
 docker inspect "$n" --format '{{.Name}} image={{.Image}} running={{.State.Running}} started={{.State.StartedAt}}' >> "$OUT/runtime.txt"
 if [ "$n" != upf ]; then
  docker inspect "$n" --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^OGS_TLS_PROFILE=' >> "$OUT/runtime.txt" || true
 fi
 docker logs --since='2026-11-17T22:07:00+08:00' --until='2026-11-17T22:11:00+08:00' "$n" 2>&1 \
  | grep -E 'SBI-TLS.*Handshake completed|PQC-TLS.*Handshake completed' >> "$OUT/handshakes.txt" || true
done
cat "$OUT/runtime.txt"
echo 'PQC handshake evidence (startup plus attachment window):'
cat "$OUT/handshakes.txt" || true
echo 'AMF/SMF/UPF attachment evidence:'
grep -aE '192\.168\.83\.130|001011234567891|Registration|registration|DNN\[|S_NSSAI|UE F-SEID|gtp_connect|UPF-Sessions' "$OUT/amf.log" "$OUT/smf.log" "$OUT/upf.log" || true
printf '\nCROSS_VM_ATTACH_EVIDENCE_SAVED\nReport: %s\nNo services or settings changed.\n' "$OUT"
