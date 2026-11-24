#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CERT_DIR="${ECDSA_CERT_DIR:-${ROOT_DIR}/ecdsa-certs}"
NFS=(nrf amf smf ausf udm udr pcf nssf bsf)

mkdir -p "${CERT_DIR}"
chmod 700 "${CERT_DIR}"
if find "${CERT_DIR}" -maxdepth 1 -type f \
    \( -name '*.key' -o -name '*.crt' -o -name '*.csr' \) | grep -q .; then
    echo "ERROR: Certificate directory already contains credentials: ${CERT_DIR}" >&2
    exit 1
fi

umask 077
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "${CERT_DIR}/ca.key"
openssl req -new -x509 -sha256 -key "${CERT_DIR}/ca.key" -out "${CERT_DIR}/ca.crt" \
    -days 3650 -subj "/CN=Open5GS ECDSA Root CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign"

for nf in "${NFS[@]}"; do
    echo "Generating P-256 ECDSA certificate for ${nf}..."
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "${CERT_DIR}/${nf}.key"
    openssl req -new -sha256 -key "${CERT_DIR}/${nf}.key" \
        -out "${CERT_DIR}/${nf}.csr" -subj "/CN=${nf}.open5gs.org"
    cat > "${CERT_DIR}/${nf}.ext" <<EXT
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth,clientAuth
subjectAltName=DNS:${nf}.open5gs.org
EXT
    openssl x509 -req -sha256 -in "${CERT_DIR}/${nf}.csr" \
        -CA "${CERT_DIR}/ca.crt" -CAkey "${CERT_DIR}/ca.key" \
        -out "${CERT_DIR}/${nf}.crt" -days 365 -extfile "${CERT_DIR}/${nf}.ext"
done
echo "ECDSA certificates created in ${CERT_DIR}"
