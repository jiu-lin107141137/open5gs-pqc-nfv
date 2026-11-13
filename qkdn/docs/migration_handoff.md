# Docker migration and application handoff

Checkpoint: **13 November 2026, Asia/Taipei**. Start with an independent,
fresh deployment. This guide does not copy live key databases or reuse old identities.

## What is ready

- Independent manager and node processes, per-node HAProxy, Ubuntu 24.04 containers.
- BB84 simulation per link, configurable loss/noise, continuous generation and
  controller-driven lifecycle, relay and alternate routes.
- PQC mutual TLS with certificate identity pins; no classical fallback.
- ETSI GS QKD 014 unicast profile: GET/POST, batches up to 16, byte-aligned
  128–4,096-bit outputs, default 256. Application keys split/combine across
  blocks and retained fragments. Relay pads consume exact lengths.
- One-time SAE retrieval, expiry and conservative recovery; read-only dashboard.

The operator reported the API, variable-size and split/combine Docker tests passed.
The last combined sixteen-check regression passed before these API/material changes:
`dist/regression/20261112T153602Z-efa91668/summary.json`. Do not claim a full
post-change regression pass until it has been rerun with all selected bundles updated.
The staged stress run completed with workload failures: at concurrency 4/8/16,
335/500, 308/1,000 and 418/2,000 deliveries matched. All reported failures were
`relay_no_paired_route`; success throughput was 2.719/2.154/1.787 deliveries/s.
This is overload characterization, not a production capacity guarantee.

## What to send your teammate

Send source directories `distributed_qkdn/`, `scripts/`, `tests/`, `docs/`,
`pyproject.toml`, and the command reference. Use the checkpoint manifest in
`docs/checkpoints/` to identify the saved source version. A source copy does not
need your Conda environment, NetSquid installation or absolute home-directory paths
for this Docker deployment and its basic API tests.

Generate fresh credentials at the destination. Exclude generated `dist/`, `.state/`,
`.pqc-build/`, `.pqc-local/`, `.chat-deps/`, `.chat-sessions/`, private certificates,
SQLite databases and live named volumes from a normal source handoff. If a whole
workspace was already shared, treat any included private credentials as shared;
use the newly generated identities for this independent deployment.

Copying files alone does not migrate Docker named-volume state. Restoring a live
QKDN with existing keys, journal consistency and identities is a separate operation;
an automated backup/restore procedure is not implemented.

## First migration test: fresh project on the current VM

Requirements: working Docker Engine and Compose plugin, host Python 3 for the
standard-library test scripts, and internet access for a first image build.
Run from the transferred repository root. Use project `qkdn-migrate`, new output
`dist/qkdn-migrate`, and dashboard port **18774**, so the current deployments stay
separate. The output directory must not already exist.

1. Verify Docker, then build the image if it is not already available. Building
   from Dockerfile stdin avoids sending project credentials or databases as build
   context. The first build compiles OpenSSL and Python and can take a while.

```bash
sudo docker version
sudo docker compose version
sudo docker image inspect qkdn-simulation:local
# If the image is absent:
sudo docker build -t qkdn-simulation:local - < distributed_qkdn/deployment/docker/Dockerfile
```

2. Generate fresh A-B-C bundles inside the image. This uses its PQC-capable
   OpenSSL/Python, avoiding dependence on the host's OpenSSL or Conda setup.

```bash
sudo docker run --rm --entrypoint /opt/python/bin/python3 \
  -v "$PWD:/workspace" -w /workspace \
  -e OPENSSL_CONF=/workspace/distributed_qkdn/config/openssl.cnf \
  qkdn-simulation:local -m distributed_qkdn.deployment.docker_setup \
  --config distributed_qkdn/config/relay_example.json \
  --output dist/qkdn-migrate --project qkdn-migrate --dashboard-port 18774
```

The command creates root-owned private deployment files, consistent with the
`sudo` commands below. Certificates default to 30 days. The offline `authority/`
directory belongs to the operator and is never mounted into runtime services.

3. Validate, start and test. This startup reuses the local image without rebuilding.

```bash
sudo docker compose -f dist/qkdn-migrate/compose.json config --quiet
sudo docker compose -f dist/qkdn-migrate/compose.json up -d --no-build --wait --wait-timeout 180
sudo docker compose -f dist/qkdn-migrate/compose.json exec node-a bash /bundle/check.sh --network
sudo python3 scripts/test_docker_etsi014.py --compose dist/qkdn-migrate/compose.json
```

Wait for generation to supply keys before the API check. It consumes fresh keys
and does not retry failed allocations. Dashboard: http://127.0.0.1:18774 on the
Docker host. This new-project migration procedure awaits operator verification.

4. Optional persistence check: stop/start, then repeat the API test with fresh keys.

```bash
sudo docker compose -f dist/qkdn-migrate/compose.json down
sudo docker compose -f dist/qkdn-migrate/compose.json up -d --no-build --wait --wait-timeout 180
sudo python3 scripts/test_docker_etsi014.py --compose dist/qkdn-migrate/compose.json
```

`down` preserves this project's named volumes. Do not use `down -v` for a
persistence check. This checks restart behavior, not migration of an existing
database to another machine. Leave unrelated projects alone.

## Repeat on your teammate's machine

Use the same source and commands in a new local directory. Build the image there,
or transfer it using Docker image save/load with matching CPU architecture.
Regenerate bundles there; generated deployments contain bind-mount relationships
and identities, so do not use old host-specific chat configurations.
Keep the first integration at A-B-C. Add the eight-node topology only after the
basic API check and the external application exchange work.

Acceptance checklist:

- All manager/node containers become healthy; PQC network checks pass.
- API test passes GET/POST, sizes, batch atomicity, bit conservation and one-time retrieval.
- Stop/start retains state and fresh delivery works again.
- Application A receives a key, communicates only its key ID to application C,
  and C obtains the same key through its own SAE identity.
- Record source checkpoint, image ID, configuration and test results without keys.

## Integrating another application

First put application containers on the generated `qkdn-migrate_qkdn` network.
In the generated A-B-C deployment, node A's ETSI endpoint is
`https://node-a:19611` and C's is `https://node-c:19613`. These names are inside
Docker; `localhost` inside an application container means that application itself.
Only the dashboard is published to the host by default.

Use the SAE-A and SAE-C client bundles independently as the working reference:
each contains its own private identity, trust material, pinned peer certificates
and OpenSSL policy. Never mount a node's private key or the offline CA into an
application. New SAE names and allowed peer pairs should be configured in a new
topology **before provisioning**; runtime SAE enrollment is not implemented.

The application TLS stack must support TLS 1.3, X25519MLKEM768 and ML-DSA-65,
load its policy before importing TLS libraries, verify the KME certificate/name,
and present its SAE certificate. An ordinary system curl or Python may not support
this policy. The bundled independent SAE client is the reference implementation;
applications should replace its Docker command adapter with direct HTTPS calls.

For A as master and C as slave:

1. A calls `GET /api/v1/keys/SAE-C/status`.
2. A calls `POST /api/v1/keys/SAE-C/enc_keys` with `{"number":1,"size":256}`.
3. A sends the returned UUID to C through the application's own channel.
4. C calls `POST /api/v1/keys/SAE-A/dec_keys` with
   `{"key_IDs":[{"key_ID":"the-returned-UUID"}]}`.
5. Both decode the base64 key and use it locally. Avoid logging keys or full responses.

Handle 400 for invalid/unavailable keys, 401 for unauthorized access and 503 for
unavailable supply or uncertain delivery. Do not transparently retry allocations
or one-time retrievals after ambiguous failures. Multicast is unsupported. Read
[the API profile](distributed_etsi014.md) for exact limits and behavior.

For applications outside Docker, plan separate endpoint publication, routing,
firewall and certificate DNS/SAN settings before provisioning. No generic external
API publication command is enabled here. Do not expose loopback backend ports.

## Next work after migration

1. Complete the fresh-project acceptance checklist and record results.
2. Have your teammate repeat it on their host with newly generated credentials.
3. Connect the smallest two-party application using direct HTTPS.
4. Agree on SAE IDs, key sizes, request rates, error handling and key-ID exchange.
5. Refresh all regression deployments and run the combined suite after the
   material/API changes; keep stress runs separate from fault tests.

Controller HA, automated credential rotation, backup/restore, full independent
conformance certification and production security assurance remain outside this
handoff. BB84 uses a trusted simulation model, not a physical quantum channel.
