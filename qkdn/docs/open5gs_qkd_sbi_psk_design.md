# Open5GS SBI over QKDN TLS 1.3 PSK

## Security profile

The project has separate PQC and QKD experiments. The PQC profile uses
OpenSSL 3.5.4 with ML-KEM hybrid key establishment and ML-DSA certificate
authentication. The QKD profile retrieves one ETSI GS QKD 014 key and supplies
it to the standard TLS 1.3 external-PSK callbacks. This is PSK authentication:
the selected SBI handshake does not also authenticate with ML-DSA X.509
certificates. Combining certificate authentication with an external PSK would
require RFC 9973 support, which this OpenSSL stack does not provide.

QKDN's own HTTPS API is a distinct connection. AMF and NRF authenticate to
their local KME APIs using their configured X.509 identities, with the
deployment's TLS/PQC settings. Those credentials protect key delivery; they
are not the authentication mechanism used on the SBI PSK handshake.

## Current SBI coverage

The current pilot applies QKD to AMF-to-NRF only:

1. AMF obtains a fresh 256-bit key and `key_ID` from KME-A through
   `enc_keys` before starting the selected SBI HTTPS request. The request is
   held off the Open5GS pollset while a bounded worker calls QKDN.
2. OpenSSL's TLS 1.3 client PSK callback supplies the key and `key_ID` to
   libcurl. The configured profile selects `TLS_AES_128_GCM_SHA256` and
   `X25519MLKEM768`.
3. NRF receives the opaque identity in OpenSSL's server PSK callback. A bounded
   TLS accept worker calls KME-B `dec_keys` for the matching grant, then
   creates the TLS session object from that key.
4. TLS 1.3 verifies the PSK binder. A missing or mismatched grant fails the
   handshake. Each SBI connection is fresh, does not use TLS session caching,
   and consumes a separate QKD key. Key bytes are cleansed after use.

Other SBI connections still use the OpenSSL PQC certificate profile. Extending
QKDN use to additional NF pairs requires assigning each NF a local SAE/KME
identity, adding a bounded grant provider to its outbound SBI path, and wiring
the server side to its own `dec_keys` endpoint. The shared SBI client/server
callbacks are compiled into the OpenSSL base; configuration and each NF's key
provider determine which links actually use QKD.

## Build and deployment

`docker/pqc-build/Dockerfile.base` defines `OPEN5GS_QKDN_SBI` when building the
hardened Open5GS base. SBI TLS continues to use OpenSSL 3.5.4; the AMF's QKDN
HTTPS client uses libcurl 8.16.0 built against that same OpenSSL.

Build the current hardened base and NF images:

```bash
./scripts/build-hardened.sh
```

Then build the QKDN-enabled AMF runtime image:

```bash
docker build \
  -f docker-open5gs/images/amf/Dockerfile.pqc-mldsa-qkdn \
  -t amf:v2.7.6-pqc-mldsa-qkdn-openssl .
```

The full-core overlay is
`docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-openssl-full-core.yaml`.
It attaches AMF and NRF to the already-running `open5gs` network and the
separate QKDN network. Its QKDN bundle paths and TLS variables are documented
in `qkdn/docs/open5gs_qkdn_fresh_setup.md`.

For a focused handshake API check independent of Open5GS and QKDN, run:

```bash
./scripts/smoke-openssl-qkd-psk.sh
```

The smoke harness verifies a successful TLS 1.3 external-PSK handshake and
rejects a mismatched key. It uses a fixed test key and never contacts QKDN.

## Limitations and next work

- The current QKD target selector is `AMF_QKDN_PSK_TARGET`; currently it is
  set to `nrf.open5gs.org`.
- A QKD SBI handshake is PSK-authenticated and does not provide the ML-DSA
  certificate identity of the PQC profile.
- Only AMF's outbound connection and NRF's inbound connection have QKDN grant
  providers wired at present. Other NF pairs remain on the PQC certificate
  profile until their SAE roles, URLs, and provider hooks are added.
- The local standalone OpenSSL callback smoke is not an end-to-end SBI/QKDN
  test. Validate the new AMF/NRF image pair against the local QKDN deployment
  before using it for performance measurements.
