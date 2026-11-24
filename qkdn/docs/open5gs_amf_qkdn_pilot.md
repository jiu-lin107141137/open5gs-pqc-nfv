# Open5GS AMF + QKDN pilot topology

For a fresh clone, local Docker image builds, credential generation, full-core
startup, subscriber provisioning and UERANSIM validation, follow the
[fresh setup runbook](open5gs_qkdn_fresh_setup.md). This document retains the
pilot architecture and focused QKDN setup details.

## First pilot boundary

The first integration milestone is a deployment boundary check: Open5GS AMF and
QKDN node A run in one container, and AMF can reach A's ETSI 014 KME endpoint
over loopback using its own SAE mutual-TLS identity. QKDN manager and node B
remain separate containers. This keeps the existing controller and peer-node
roles intact while testing the requirement that NF and its local QKD service
share a container.

```mermaid
flowchart LR
  subgraph amfbox[AMF container]
    AMF[Open5GS AMF]
    SA[SAE-A credential]
    PROXY_A[QKDN A HAProxy]
    NODE_A[QKDN node A / KME]
    AMF -->|HTTPS mutual TLS via 127.0.0.1| PROXY_A
    SA -. used by AMF client .-> AMF
    PROXY_A --> NODE_A
  end
  MANAGER[QKDN manager]
  NODE_B[QKDN node B / KME]
  AMF -. SBI .-> NRF[Open5GS NRF]
  MANAGER <-->|PQC control RPC| NODE_A
  MANAGER <-->|PQC control RPC| NODE_B
  NODE_A <-->|PQC QKD simulation transport| NODE_B
  NODE_B -->|ETSI 014 HTTPS for SAE-B| SAE_B[Remote SAE-B client]
```

The A proxy must accept traffic from both AMF loopback and the QKDN network so
the remote SAE-B can reach A. The KME backend remains on loopback. The first
prototype must therefore verify which interface/port is exposed in Compose and
must not publish the KME port on the host. Container-network access is limited
to the QKDN network; AMF's local caller uses `127.0.0.1`.

## Identity and key ownership

- QKDN node A owns the local KME identity and persistent key-store state.
- Open5GS AMF uses the SAE-A client certificate and private key. It does not
  read the KME's server private key.
- Node B and remote SAE-B retain independent identities and state.
- Manager retains its controller identity and does not receive SAE key grants.
- SAE-A and SAE-B are configured as reciprocal peers in the QKDN topology.
- AMF requests a key from the local KME using
  `GET/POST /api/v1/keys/{SAE-B}/enc_keys`; the remote endpoint retrieves the
  matching grant through `dec_keys` using the returned key ID.

The SAE-A private key is provisioned as a separate read-only secret mount in
the AMF container. It must not be copied into the QKDN node bundle. QKDN
identity credentials and the AMF SAE credential have different roles even when
both are mounted in the same container.

## Startup and health contract

The AMF image must contain compatible QKDN Python/OpenSSL 3.5 runtime
dependencies and HAProxy. A small PID 1 supervisor starts the QKDN node and AMF,
forwards termination signals, and stops both if either process exits. It must
not start the manager or node B in this image.

Readiness requires all of the following:

1. QKDN node A has started its RPC and ETSI backends and HAProxy.
2. `127.0.0.1:<A etsi_port>` accepts TLS using A's certificate.
3. The AMF daemon itself makes an authenticated ETSI 014 `status` request as
   SAE-A for SAE-B when `AMF_QKDN_STATUS_URL` is configured.
4. Open5GS AMF process remains running.

This startup probe is an idempotent GET and does not allocate or retrieve key
material. Key allocation/retrieval is a later API milestone; using delivered
keys in SBI TLS is deliberately outside this step.

### Recorded validation

On 2026-11-17, the AMF process logged
`QKDN KME status probe succeeded [HTTP 200]`. This confirms the daemon's own
SAE-A mutual-TLS request reached the local QKDN KME and received a successful
status response. It does not yet confirm QKD-key allocation or use in an SBI
TLS handshake.

## Combined-image prototype added

The image definition is in
`docker-open5gs/images/amf/Dockerfile.pqc-mldsa-qkdn`. It packages the AMF
binary with `qkdn-client.c` from the OpenSSL hardened base and compiles QKDN's Python against the same
OpenSSL 3.5/Jammy base as Open5GS, and copies both into the hardened runtime.
The supervisor starts QKDN node A and AMF as separate child processes, forwards
termination signals, and stops the other process if either one exits. The
Compose overlay joins the existing Open5GS network and an externally created
QKDN network, assigning the `node-a.qkdn.test` network alias. QKDN state persists in its
own Docker volume; node and SAE bundles are mounted read-only.

The QKDN bundle-preparation image is built separately. The combined AMF image
uses the hardened AMF image and compiles its QKDN Python runtime against the
same Ubuntu/OpenSSL base, avoiding a binary copied from QKDN's Ubuntu 24.04
image into Open5GS' Ubuntu 22.04 runtime:

```bash
sudo docker build -t qkdn-simulation:local - \
  < qkdn/distributed_qkdn/deployment/docker/Dockerfile
sudo docker image inspect open5gs-pqc-deps:openssl35
sudo docker image inspect amf:v2.7.6-pqc-mldsa-hardened
tar -cf - \
  docker-open5gs/images/amf/Dockerfile.pqc-mldsa-qkdn \
  docker-open5gs/images/amf/qkdn-amf-entrypoint.sh | \
  sudo docker build -f docker-open5gs/images/amf/Dockerfile.pqc-mldsa-qkdn \
    -t amf:v2.7.6-pqc-mldsa-qkdn-openssl -
```

The repository's `scripts/build-hardened.sh` creates the `open5gs-pqc-deps`
and hardened AMF images if either is missing. It builds all hardened NF images
and UPF, so it takes longer than the combined-image build.

The custom Dockerfile currently compiles Python 3.10.22, the final Python 3.10
release, because the QKDN package metadata still requires Python `<3.11`.
Python 3.10 is end-of-life; this pilot runtime should move to a supported Python
release after the QKDN compatibility range is updated.

The overlay expects `QKDN_NODE_A_BUNDLE` to point at the prepared node-A bundle,
`QKDN_SAE_A_BUNDLE` to point at SAE-A's client bundle, and
`QKDN_DOCKER_NETWORK` to name the existing QKDN deployment's Docker network.
The QKDN generated Compose project must not also start its own node-A
container; node-A is supplied by the AMF service in this pilot. No host port is
published for ETSI 014. The QKDN network still reaches the node-A proxy so
node-B can deliver/retrieve matching grants.

The pilot topology input is
`qkdn/distributed_qkdn/config/open5gs_amf_pilot.json`. Prepare it into a new
directory (the prepare command refuses to overwrite an existing deployment):

```bash
docker run --rm --entrypoint /opt/python/bin/python3 \
  -v "$PWD/qkdn:/workspace" -w /workspace \
  -e OPENSSL_CONF=/workspace/distributed_qkdn/config/openssl.cnf \
  qkdn-simulation:local -m distributed_qkdn.deployment.docker_setup \
  --config distributed_qkdn/config/open5gs_amf_pilot.json \
  --output dist/qkdn-amf-pilot-fqdn --project qkdn-amf-pilot-fqdn
```

This prepares independent manager, node-A, node-B, and SAE bundles. Use
`dist/qkdn-amf-pilot-fqdn/bundles/node-A` as `QKDN_NODE_A_BUNDLE`; launch only
`manager` and `node-b` from its generated Compose project. Its network name is
`qkdn-amf-pilot-fqdn_qkdn`, which is the value for `QKDN_DOCKER_NETWORK`. When
combining Compose files, include the normal Open5GS basic topology, then
`docker-compose.pqc-mldsa.yaml` for the certificate mount,
`docker-compose.pqc-mldsa-hardened.yaml` for the hardened NF image tags, and
the QKDN AMF overlay. Keep this order so the hardened tags override the plain
ML-DSA image tags while retaining the certificate volumes.

## API smoke test from the AMF container

### Recorded result

The operator ran the non-consuming `status` request from the AMF container and
received HTTP 200 from KME A. TLS evidence reported TLS 1.3,
`X25519MLKEM768`, ML-DSA-65 signatures on both sides, and the expected SAE-A / 
SAE-B association. The response showed 45 stored 256-bit keys. This validates
container-local reachability and SAE mutual TLS; it does not show the AMF
daemon calling QKDN.

After the images are built and the deployment is prepared, change only the
SAE-A bundle's node-A connection address to loopback. Its TLS server name stays
`node-a.qkdn.test`, matching the certificate SAN used by the QKDN HTTPS API:

```bash
QKDN_SAE_CFG="$PWD/qkdn/dist/qkdn-amf-pilot-fqdn/bundles/sae-SAE-A/deployment.json" \
python3 -c 'import json,os; p=os.environ["QKDN_SAE_CFG"]; d=json.load(open(p)); next(n for n in d["nodes"] if n["id"]=="A")["host"]="127.0.0.1"; open(p,"w").write(json.dumps(d,indent=2)+"\n")'
export QKDN_NODE_A_BUNDLE="$PWD/qkdn/dist/qkdn-amf-pilot-fqdn/bundles/node-A"
export QKDN_SAE_A_BUNDLE="$PWD/qkdn/dist/qkdn-amf-pilot-fqdn/bundles/sae-SAE-A"
export QKDN_DOCKER_NETWORK=qkdn-amf-pilot-fqdn_qkdn
export MLDSA_CERT_DIR=/absolute/path/to/your/mldsa-certs
```

The QKDN AMF overlay configures the native AMF startup probe with this URL,
CA, SAE identity and a `node-a.qkdn.test:19611` to `127.0.0.1` resolve override. It loads
SAE-A's certificate and key filename from the mounted bundle's
`pki/identities.json`; no private-key path needs to be copied into the AMF
configuration. If QKDN is unavailable or returns a non-200 response, AMF
initialization fails; temporary connection failures and HTTP 503 responses are
retried before it exits.

Start the QKDN manager and remote node B, deliberately leaving out its
standalone node A service:

```bash
docker compose -f qkdn/dist/qkdn-amf-pilot-fqdn/compose.json up -d manager node-b
```

Start/recreate AMF using the same Open5GS Compose files normally used for this
deployment, with `docker-compose.pqc-mldsa-qkdn-amf.yaml` as the final overlay.
For the basic Compose example, start it with:

```bash
docker compose \
  -f docker-open5gs/compose-files/basic/docker-compose.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-amf.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-smoke.yaml \
  up -d --no-build amf
```

The smoke overlay clears only the host-published SCTP 38412 mapping. AMF still
has its internal listener; this is enough for the local QKDN API check. Do not
use this overlay when an external gNB needs to connect through the WSL host.

Then run this non-consuming authenticated status request from inside the AMF
container:

```bash
docker compose \
  -f docker-open5gs/compose-files/basic/docker-compose.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-amf.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-smoke.yaml \
  exec -T amf bash /opt/qkdn/sae-a/run.sh status --peer-sae SAE-B
```

A successful result has `"status": 200` and TLS evidence identifying KME A.
Connection refusal usually means node A/HAProxy did not start; certificate or
identity errors indicate a bundle/SAE authorization mismatch. This proves that
a client process inside the AMF container can reach the local KME over loopback
with SAE mutual TLS. **It does not yet prove the Open5GS AMF daemon itself calls
QKDN**; this manual command exercises the independent reference client. The
AMF daemon's own startup probe is reported in its logs as `QKDN KME status
probe succeeded [HTTP 200]`.

The isolated two-NF pilot is validated for the QKDN API and AMF-to-NRF QKD PSK
SBI path. The Docker topology generator rewrites node A's proxy bind to
`0.0.0.0`, advertises it as `node-a.qkdn.test`, and leaves the KME backend on
loopback. SAE-A's client credential is mounted separately from the node bundle;
the node bundle contains only node A's KME identity. The AMF startup probe is an
initialization gate. Full-core UERANSIM registration, PDU Session establishment,
and user-plane connectivity to the UPF gateway and external IP have also been
validated; see the fresh setup runbook for the procedure.

The operator has now observed matching AMF/NRF QKDN identity fingerprints,
successful AMF registration and NRF subscription creation after the NRF
retrieved the matching key. This validates the pilot AMF-to-NRF QKD PSK SBI
path. The full-core UE and user-plane validation is recorded in
[`progress_handoff_2026-11-18.md`](progress_handoff_2026-11-18.md).

## Full-core QKDN pilot

After the isolated AMF-to-NRF handshake is validated, the full-core overlay
attaches the same QKDN-enabled AMF and NRF to the `open5gs` SBI network. The
remaining NFs keep the hardened ML-DSA image and use the same NRF. Stop any
standalone default AMF/NRF first so their `amf.open5gs.org` and
`nrf.open5gs.org` aliases do not compete with the pilot services:

```bash
sudo docker stop nrf amf 2>/dev/null || true
```

Start the database and remaining core NFs, deliberately excluding the default
AMF and NRF. `--no-deps` prevents Compose from starting those excluded services:

```bash
sudo env MLDSA_CERT_DIR="$PWD/mldsa-certs" \
  docker compose --env-file docker-open5gs/.env.example \
    -f docker-open5gs/compose-files/basic/docker-compose.yaml \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa.yaml \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml \
    up -d --build --no-deps db ausf udm udr nssf bsf pcf smf upf
```

Then recreate the pilot AMF and NRF on `open5gs` and the existing QKDN network:

```bash
sudo env \
  QKDN_NODE_A_BUNDLE="$PWD/qkdn/dist/qkdn-amf-pilot-fqdn/bundles/node-A" \
  QKDN_SAE_A_BUNDLE="$PWD/qkdn/dist/qkdn-amf-pilot-fqdn/bundles/sae-SAE-A" \
  QKDN_SAE_B_BUNDLE="$PWD/qkdn/dist/qkdn-amf-pilot-fqdn/bundles/sae-SAE-B" \
  QKDN_DOCKER_NETWORK=qkdn-amf-pilot-fqdn_qkdn \
  MLDSA_CERT_DIR="$PWD/mldsa-certs" \
  AMF_QKDN_TLS_GROUP=X25519MLKEM768 \
  AMF_QKDN_TLS_DEBUG=0 \
  docker compose \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-openssl-full-core.yaml \
    up -d --no-build --force-recreate nrf amf
```

The AMF listens on SCTP 38412 inside its container. In the current WSL2
environment, publishing that port to the host fails because the kernel lacks
the `xt_sctp` netfilter module, so the full-core overlay currently omits the
host port mapping. A gNB attached to the `open5gs` Docker network connects to
the AMF's `amf.open5gs.org:38412` endpoint directly; this path has been
validated with UERANSIM. An external gNB needs a host/kernel with SCTP DNAT
support or another working SCTP path. See
[`progress_handoff_2026-11-18.md`](progress_handoff_2026-11-18.md) for current
status and next steps.
