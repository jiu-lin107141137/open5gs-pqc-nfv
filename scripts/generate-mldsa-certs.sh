#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CERT_DIR="${ROOT_DIR}/mldsa-certs"
OPENSSL_IMAGE="open5gs-pqc-deps:openssl35"

NFS=(nrf amf smf ausf udm udr pcf nssf bsf)

mkdir -p "${CERT_DIR}"
chmod 700 "${CERT_DIR}"

# Refuse to overwrite an existing CA or NF credential.
if find "${CERT_DIR}" -maxdepth 1 -type f \
    \( -name '*.key' -o -name '*.crt' -o -name '*.csr' \) \
    | grep -q .; then
    echo "ERROR: Certificate directory already contains credentials."
    echo "Directory: ${CERT_DIR}"
    exit 1
fi

openssl_cmd() {
    docker run --rm \
        --user "$(id -u):$(id -g)" \
        -e OPENSSL_CONF=/etc/ssl/openssl.cnf \
        -v "${CERT_DIR}:/certs" \
        -w /certs \
        "${OPENSSL_IMAGE}" \
        /opt/openssl-pqc/bin/openssl "$@"
}

umask 077

echo "Generating ML-DSA-65 CA..."

openssl_cmd genpkey \
    -algorithm ML-DSA-65 \
    -out ca.key

openssl_cmd req \
    -new \
    -x509 \
    -key ca.key \
    -out ca.crt \
    -days 3650 \
    -subj "/CN=Open5GS PQC Root CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign"

for nf in "${NFS[@]}"; do
    echo "Generating certificate for ${nf}..."

    openssl_cmd genpkey \
        -algorithm ML-DSA-65 \
        -out "${nf}.key"

    openssl_cmd req \
        -new \
        -key "${nf}.key" \
        -out "${nf}.csr" \
        -subj "/CN=${nf}.open5gs.org"

    cat > "${CERT_DIR}/${nf}.ext" <<EXT
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth,clientAuth
subjectAltName=DNS:${nf}.open5gs.org
EXT

    openssl_cmd x509 \
        -req \
        -in "${nf}.csr" \
        -CA ca.crt \
        -CAkey ca.key \
        -out "${nf}.crt" \
        -days 365 \
        -extfile "${nf}.ext"
done

echo "Certificate generation completed."
