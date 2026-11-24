# Open5GS + QKDN fresh setup (Ubuntu / WSL2)

This guide starts from a fresh checkout and builds images locally. It does not
use a project image registry. UERANSIM is also built locally from the upstream
v3.2.7 source tag; Docker must still download Ubuntu base images and build
dependencies from their public package/source servers.

The tested topology uses an Open5GS full core, AMF-local QKDN node A, separate
QKDN manager and node B, and containerized UERANSIM. The gNB joins the existing
`open5gs` Docker network and reaches AMF internally over SCTP. No SCTP port is
published on the WSL host.

## 1. Install Docker Engine and Compose v2

On Ubuntu (including Ubuntu in WSL2), install the Ubuntu packages:

```bash
sudo apt update
sudo apt install -y docker.io docker-compose-v2 git python3
sudo service docker start
sudo docker version
sudo docker compose version
```

Use `docker compose` with a space; the legacy `docker-compose` command is not
used. Ubuntu's `docker-compose-v2` package is available for Jammy and Noble. If
using Docker's official apt repository instead of Ubuntu's packages, install
`docker-compose-plugin` alongside Docker Engine. See the [Docker Engine Ubuntu
instructions](https://docs.docker.com/engine/install/ubuntu/) and [Compose
plugin instructions](https://docs.docker.com/compose/install/linux/).

With WSL2, start the daemon after opening the distro if it is not already
running:

```bash
sudo service docker start
```

## 2. Clone the repository

Replace `<REPO_URL>` with the project's Git remote:

```bash
git clone <REPO_URL> open5gs-pqc-nfv
cd open5gs-pqc-nfv
```

Run the remaining commands from the repository root. The examples use `sudo`
for Docker because membership in the `docker` group is optional.

## 3. Build the Open5GS hardened images and local credentials

The first image build downloads and compiles OpenSSL, Open5GS and NF runtime
dependencies. It can take a while on a fresh Docker cache. Subsequent builds
reuse cached layers.

```bash
sudo ./scripts/build-hardened.sh
sudo ./scripts/generate-mldsa-certs.sh
```

The second command creates a local `mldsa-certs/` CA and per-NF ML-DSA
credentials using the locally built `open5gs-pqc-deps:openssl35` image. These
files are local test secrets; do not commit or share them. The directory must
be empty before running the generator.

## 4. Build the QKDN and OpenSSL AMF runtime images

Build the image used to prepare QKDN bundles, then the QKDN-capable AMF runtime:

```bash
sudo docker build -t qkdn-simulation:local - \
  < qkdn/distributed_qkdn/deployment/docker/Dockerfile

tar -cf - \
  docker-open5gs/images/amf/Dockerfile.pqc-mldsa-qkdn \
  docker-open5gs/images/amf/qkdn-amf-entrypoint.sh | \
  sudo docker build \
    -f docker-open5gs/images/amf/Dockerfile.pqc-mldsa-qkdn \
    -t amf:v2.7.6-pqc-mldsa-qkdn-openssl -
```

The hardened base build enables the OpenSSL TLS 1.3 external-PSK callbacks.
The hardened base already contains the AMF binary with its QKDN key-allocation
provider. The runtime image packages it with the local QKDN node process.

```bash
./scripts/smoke-openssl-qkd-psk.sh
```

## 5. Generate a private QKDN test deployment

The generated `dist/` directory contains test private keys and is ignored by
Git. Generate a fresh deployment:

```bash
sudo docker run --rm \
  --user "$(id -u):$(id -g)" \
  --entrypoint /opt/python/bin/python3 \
  -v "$PWD/qkdn:/workspace" -w /workspace \
  -e OPENSSL_CONF=/workspace/distributed_qkdn/config/openssl.cnf \
  qkdn-simulation:local \
  -m distributed_qkdn.deployment.docker_setup \
  --config distributed_qkdn/config/open5gs_amf_pilot.json \
  --output dist/qkdn-amf-pilot-fqdn \
  --project qkdn-amf-pilot-fqdn
```

The output directory must not already exist. Make SAE-A use loopback for the
local node A endpoint; the TLS server name remains `node-a.qkdn.test`:

```bash
QKDN_SAE_CFG="$PWD/qkdn/dist/qkdn-amf-pilot-fqdn/bundles/sae-SAE-A/deployment.json" \
python3 -c 'import json,os; p=os.environ["QKDN_SAE_CFG"]; d=json.load(open(p)); next(n for n in d["nodes"] if n["id"]=="A")["host"]="127.0.0.1"; open(p,"w").write(json.dumps(d,indent=2)+"\n")'
```

Start only the manager and node B. Node A runs inside AMF:

```bash
sudo docker compose \
  -f qkdn/dist/qkdn-amf-pilot-fqdn/compose.json \
  up -d manager node-b
```

## 6. Start the remaining Open5GS core NFs

This starts MongoDB and the hardened NFs other than NRF and AMF. The UERANSIM
UPF overlay removes the host-facing GTP-U advertise address and lets the UPF
advertise its address on the Docker network:

```bash
sudo env MLDSA_CERT_DIR="$PWD/mldsa-certs" \
  docker compose --env-file docker-open5gs/.env.example \
    -f docker-open5gs/compose-files/basic/docker-compose.yaml \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa.yaml \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-ueransim-upf.yaml \
    up -d --no-deps db ausf udm udr nssf bsf pcf smf upf
```

Wait until `db`, `udr`, `pcf`, `ausf`, `udm`, `nssf`, `bsf`, `smf`, and `upf`
are running. The database must be available before UDR and PCF initialize.

## 7. Build and start the QKDN-enabled NRF and AMF

Set the local bundle paths and the external QKDN network name. The NRF uses the
hardened OpenSSL image. Compose builds the QKDN-enabled AMF runtime image:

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
    up -d --build nrf amf
```

Check AMF and NRF before proceeding:

```bash
sudo docker logs --tail 60 open5gs-qkdn-pilot-amf-1
sudo docker logs --tail 60 open5gs-qkdn-pilot-nrf-1
```

AMF should report `QKDN KME status probe succeeded` and `NF registered`.
AMF/NRF should log matching `[QKDN-PSK]` identity fingerprints during SBI
connections.

## 8. Build and start WebUI and UERANSIM locally

The compose file builds UERANSIM v3.2.7 from source and builds the Open5GS
WebUI locally. No prebuilt project image or GHCR login is needed.

```bash
sudo docker compose --env-file docker-open5gs/.env.example \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-ueransim.yaml \
  up -d --build webui gnb
```

Wait for UERANSIM gNB logs to show `NG Setup procedure is successful`:

```bash
sudo docker logs --tail 50 qkdn-ueransim-gnb-1
```

## 9. Create the test subscriber

Open `http://localhost:9999`. The fresh WebUI defaults are username `admin`
and password `1423`. Add a subscriber matching
`docker-open5gs/configs/internal/ueransim/ue.yaml`:

| Field | Value |
| --- | --- |
| IMSI / SUPI | `001011234567891` |
| K | `00000000000000000000000000000000` |
| Operator type | `OPC` |
| OPc | `00000000000000000000000000000000` |
| AMF | `8000` |
| DNN | `internet` |
| S-NSSAI SST | `1` |
| S-NSSAI SD | `000001` |

These are public sample credentials for simulation only. Do not use them for a
real subscriber.

## 10. Start the UE and verify end-to-end traffic

```bash
sudo docker compose --env-file docker-open5gs/.env.example \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-ueransim.yaml \
  up -d ue
```

Successful UERANSIM logs should include `Initial Registration is successful`
and `PDU Session establishment is successful`. Verify the assigned address
and user-plane connectivity:

```bash
sudo docker exec qkdn-ueransim-ue-1 ip addr show uesimtun0
sudo docker exec qkdn-ueransim-ue-1 ping -I uesimtun0 -c 4 10.45.0.1
sudo docker exec qkdn-ueransim-ue-1 ping -I uesimtun0 -c 4 1.1.1.1
```

## WSL2 note

The tested WSL2 kernel lacked `xt_sctp`, so Docker could not publish
`38412/SCTP` to the host. This deployment does not publish it: the gNB runs in
Docker and reaches `amf.open5gs.org:38412` on the internal `open5gs` network.
External gNBs require a host/kernel with working SCTP DNAT support.

## Local artifacts and cleanup

Do not commit `mldsa-certs/`, `qkdn/dist/`, Docker volumes, or subscriber
credentials. Every tester should generate their own PKI, QKDN bundles, and
MongoDB subscriber. To stop the test containers while preserving data, use
`docker compose stop` for the corresponding Compose projects; do not add `-v`
to `down` unless intentionally deleting persistent state.

## Restart after a WSL/host reboot

If the checkout, generated credentials/bundles, Docker images and named
volumes are still present, do not rebuild or regenerate them. From the
repository root, start Docker and bring the existing Compose services back up:

```bash
sudo service docker start

sudo docker compose \
  -f qkdn/dist/qkdn-amf-pilot-fqdn/compose.json \
  up -d manager node-b

sudo env MLDSA_CERT_DIR="$PWD/mldsa-certs" \
  docker compose --env-file docker-open5gs/.env.example \
    -f docker-open5gs/compose-files/basic/docker-compose.yaml \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa.yaml \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml \
    -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-ueransim-upf.yaml \
    up -d --no-build --no-deps db ausf udm udr nssf bsf pcf smf upf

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
    up -d --no-build nrf amf

sudo docker compose --env-file docker-open5gs/.env.example \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-ueransim.yaml \
  up -d --no-build webui gnb ue
```

These commands reuse the MongoDB subscriber and QKDN state volumes. Check
`sudo docker ps`; then check the AMF/gNB/UE logs if any service is not `Up` or
the UE does not re-register. Do not run `docker compose down -v` for a normal
reboot, because `-v` deletes persisted subscriber and QKDN state.
