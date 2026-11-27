#!/bin/sh
# Forced-trigger matrix: curl version x force (0 none, 2 GET only, 1 POST
# only) x workaround (0/1). A throwaway self-signed test certificate is made
# inside the container and never leaves it.
set -e
cd /repro
[ -f key.pem ] || openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 \
    -nodes -keyout key.pem -out cert.pem -days 1 -subj /CN=localhost 2>/dev/null
ROUNDS=${ROUNDS:-20}
for v in 8.16.0 8.23.0; do for fix in 0 1; do for f in 0 2 1; do
  python3 server.py 8443 cert.pem key.pem 2 multi-record rev 300 1 150 \
      >/tmp/srv.log 2>&1 &
  S=$!; sleep 0.5
  printf 'curl %s force=%s fix=%s: ' "$v" "$f" "$fix"
  timeout 300 ./forced-$v https://127.0.0.1:8443 "$ROUNDS" "$f" "$fix" | grep RESULT
  kill $S; wait $S 2>/dev/null || true
done; done; done
