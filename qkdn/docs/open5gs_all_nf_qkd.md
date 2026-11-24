# Open5GS all-NF QKDN SBI deployment

This deployment applies OpenSSL 3.5 TLS 1.3 external-PSK callbacks to all nine
SBI Network Functions: NRF, AMF, SMF, AUSF, UDM, UDR, PCF, NSSF, and BSF. Each
NF has its own SAE identity and KME node. The QKDN topology provides a direct
simulated link for every pair, so the peer map can route SBI connections by the
target NF's FQDN. UPF remains outside SBI and does not use this QKDN client.

The QKD keys are delivered through the ETSI GS QKD 014 interface and used as
TLS 1.3 external PSKs. QKDN's own SAE-to-KME HTTPS traffic is authenticated
with its ML-DSA certificate identities. The generated bundles contain private
keys; keep them local and out of Git.

The simulation replenishes link inventory to 32,768 bits (128 256-bit keys)
and resumes below 24,576 bits (96 keys), checking each link every 10 seconds.
This keeps a useful per-peer reserve without continuously running all 36 link
generators at full speed on a development workstation. Increase these values
for longer load runs if the host can sustain the added QKDN CPU load.

The high-traffic AMF-NRF link (AB) uses an 8,192-bit raw batch and produces a
1,024-bit output per round. Other links use a 4,096-bit batch and 256-bit output.
This profile prevents the AMF-NRF key pool from draining under NF registration
and heartbeat traffic while keeping the generator load bounded.

## Build and provision the local QKDN topology

Build the QKDN simulator image if it is not already present:

```bash
sudo docker build -f qkdn/distributed_qkdn/deployment/docker/Dockerfile \
  -t qkdn-simulation:local qkdn
```

Generate the QKDN Compose deployment and per-SAE bundles with the simulator's
OpenSSL 3.5. Output is created as root under `qkdn/dist` when Docker runs with
sudo, so transfer ownership to the current account afterward:

```bash
sudo docker run --rm \
  --entrypoint /opt/python/bin/python3 \
  -v "$PWD/qkdn:/repo/qkdn:ro" \
  -v "$PWD/qkdn/dist:/out" \
  -w /repo/qkdn \
  qkdn-simulation:local \
  -m distributed_qkdn.deployment.docker_setup \
  --config /repo/qkdn/distributed_qkdn/config/open5gs_all_nf.json \
  --output /out/open5gs-all-nf \
  --project qkdn-open5gs-all-nf

sudo chown -R "$(id -u):$(id -g)" qkdn/dist/open5gs-all-nf
```

Start the QKDN manager and nine KMEs:

```bash
sudo docker compose -f qkdn/dist/open5gs-all-nf/compose.json up -d
```

## Start Open5GS with QKDN on all SBI peers

In the same shell, load bundle paths and set the certificate directory used by
the existing Open5GS baseline configuration:

```bash
source scripts/open5gs-all-nf-qkdn-env.sh
export MLDSA_CERT_DIR="$PWD/mldsa-certs"
```

Start the core with its regular configuration plus the QKDN overlay:

```bash
sudo --preserve-env=QKDN_DOCKER_NETWORK,QKDN_SAE_NRF_BUNDLE,QKDN_SAE_AMF_BUNDLE,QKDN_SAE_SMF_BUNDLE,QKDN_SAE_AUSF_BUNDLE,QKDN_SAE_UDM_BUNDLE,QKDN_SAE_UDR_BUNDLE,QKDN_SAE_PCF_BUNDLE,QKDN_SAE_NSSF_BUNDLE,QKDN_SAE_BSF_BUNDLE,MLDSA_CERT_DIR \
  docker compose --env-file docker-open5gs/.env.example \
  -f docker-open5gs/compose-files/basic/docker-compose.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-all-nf.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-ueransim-upf.yaml \
  up -d --no-build
```

The QKDN overlay starts NRF immediately and delays the other SBI NFs by the
configurable `OPEN5GS_STARTUP_WARMUP_SECONDS` value in
`docker-open5gs/.env.example` (default: 10 seconds). Raise it for slower hosts,
or set it to `0` to disable the delay. Start the QKDN manager and KMEs before
starting Open5GS. This delay gives those services time to initialize; it is not
a substitute for a QKDN readiness check.

The overlay attaches every SBI NF to both the regular `open5gs` network and
the generated QKDN network. It leaves UPF on the regular core network. The AMF
SCTP host port is suppressed in this overlay for WSL environments that lack
the `xt_sctp` iptables module; gNB containers on the `open5gs` Docker network
can still connect to AMF's container port.

To stop the services:

```bash
sudo docker compose \
  -f docker-open5gs/compose-files/basic/docker-compose.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-all-nf.yaml \
  -f docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-ueransim-upf.yaml \
  down
sudo docker compose -f qkdn/dist/open5gs-all-nf/compose.json down
```

The all-pairs mesh is an integration topology for simulation. A physical QKDN
deployment should use the links and peer relationships actually provisioned by
its KMEs, rather than assume that every NF pair has a direct quantum link.
