# Docker distributed testing

For a clean setup on another host or an isolated migration test on this VM, use
the [migration and teammate handoff guide](../../../docs/migration_handoff.md).
It covers image building, fresh provisioning, API checks and external SAE integration.

## Alternate relay route around an offline node

For the larger eight-node, twelve-link deployment, see the
[mesh topology guide](../../../docs/distributed_mesh.md).

An isolated four-node project is prepared at `dist/qkdn-diamond`, with links
A–B, B–C, A–D and D–C, and SAEs at A/C. The existing bounded controller route
selection supports this graph; no change to the live A–B–C topology is required.

```bash
sudo docker compose -f dist/qkdn-diamond/compose.json up -d --wait --wait-timeout 180
sudo python3 scripts/test_docker_alternate_route.py
```

Dashboard: http://127.0.0.1:18771. The test waits for exact paired inventory on
both paths. It verifies A–B–C first, stops only this project's B and verifies a new
request completes A–D–C, then restores B and verifies A–B–C again. Every phase
compares endpoint keys privately, checks the completed controller plan, audits
exact hop-copy consumption (2/3/1 local blocks), confirms the intermediate node has
no SAE grant, and checks repeated retrieval is rejected. Transactions are distinct;
no failed/uncertain request is automatically retried. Avoid concurrent SAE requests
or fault tests in this project.

This demonstrates route choice for new allocations, not migration of in-flight
transactions. B is started during cleanup if a failure occurs. Other test projects
remain unchanged. Stop these six extra containers afterward:

```bash
sudo docker compose -f dist/qkdn-diamond/compose.json stop
```

To provision on a fresh checkout (new output only):

```bash
conda activate netSquid
export OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf"
python -m distributed_qkdn.deployment.docker_setup \
  --config distributed_qkdn/config/diamond_example.json --output dist/qkdn-diamond \
  --project qkdn-diamond --dashboard-port 18771
```

It reuses the Ubuntu image, with isolated credentials, network and volumes. No
image rebuild is needed. This new Docker scenario is pending verification; local
tests cover graph selection with depleted/offline paths and metadata assertions.

## Interrupted channel activation and restart

Close other tests/chat clients, keep the main relay deployment running, and run:

```bash
sudo python3 scripts/test_docker_config_recovery.py
```

The scenario saves original AB policy metadata in a private
`config-check-original-<unique>.json` beside the main Compose file, temporarily
replaces B, then rejects a controller RPC after B durably activates a new loss
setting. This models interruption after endpoint persistence; it is not packet-loss
injection. Manager/A/B must retain the pending proposal and blocked gates.

The temporary B is removed and normal B starts from its existing state. A blocked
`run-link` must fail without adding any AB session at either endpoint. Controller
`reconcile` must finish the same proposal/version at A/B; original parameters are
then restored using a newer version. Fresh diagnostic generation and SAE relay
must work. No started or uncertain mutation is automatically retried; reconciliation
is an explicit controller command for the journaled proposal.

This deliberately changes AB briefly and restarts B, affecting both its links.
Normal failure/Ctrl+C cleanup attempts to restore B and the saved policy. SIGKILL
of the host script can prevent cleanup; retain the saved metadata and inspect AB
control before continuing. No raw keys are printed, no volumes are deleted, and
no image rebuild/source refresh is needed with the current prepared deployment.
This standalone Docker scenario passed in the operator run, including restart
gating, same-version reconciliation, policy restoration and fresh QKD/relay.

## Key expiry during relay forwarding

For repeatable short-TTL readiness, the test now pauses only this isolated
project's AB/BC links, waits 12.25 seconds for old test inventory to expire, resumes
both, and issues fresh independent diagnostic rounds before each relay stage.
This aligns the two links rather than waiting for their independent generation
cycles to overlap in an eight-second remaining-lifetime window. Both links must
initially be running with no pending updates. Resume is attempted even on Ctrl+C
or a failed warmup; TTLs and stored key records are never edited. Allow 1–2 minutes.
The main relay project and other expiry deployments are not affected.

A separate A–B–C deployment is prepared at `dist/qkdn-relay-expiry` with 12-second
keys, 30-second reservations and dashboard port 18770. Reservation lifetime is
longer than key lifetime so the injected delay reaches actual key expiry. Start
and test from the repository root:

```bash
sudo docker compose -f dist/qkdn-relay-expiry/compose.json up -d --wait --wait-timeout 180
sudo python3 scripts/test_docker_relay_expiry.py
```

The test verifies baseline delivery, temporarily replaces B with a test wrapper,
and waits for exact paired AB/BC key IDs with enough remaining lifetime after B
replacement. A generic 503 is not sufficient: a pre-forward failure such as
`relay_no_paired_route` fails the test instead of counting as delay activation.
The wrapper delays its outgoing forward until after the outgoing keys expire. Real sockets
and PQC TLS are retained. The SAE must receive 503 without keys. A private metadata
marker confirms the late forwarding attempt was rejected; audits check no source
or destination grant, consumed upstream copies, and expired/cleared destination
material. Expiry maintenance may require a heartbeat after a rejected transaction
rolls back. Normal B is restored in cleanup and fresh relay delivery is checked.

Normal RPC deadlines can reject the SAE request before the delayed hop completes.
The separate late-hop marker and lifecycle audit prove expiry handling regardless;
the test does not claim expiry is the sole cause of the initial 503. It does not
disable production timeouts, extend key lifetimes, print keys or record ciphertext.
Avoid other requests in this test project. Existing relay/direct/expiry projects
remain untouched. No image rebuild is required with the current Ubuntu image.

Stop the additional containers afterward:

```bash
sudo docker compose -f dist/qkdn-relay-expiry/compose.json stop
```

For a fresh checkout, provision a new directory before startup:

```bash
conda activate netSquid
export OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf"
python -m distributed_qkdn.deployment.docker_setup \
  --config distributed_qkdn/config/relay_expiry_example.json \
  --output dist/qkdn-relay-expiry --project qkdn-relay-expiry --dashboard-port 18770
```

## End-to-end SAE HTTPS expiry

An isolated A–B project is prepared at `dist/qkdn-expiry`, using 30-second keys,
three-second reservations, an 8192-bit pool and dashboard port 18769. It has its
own credentials/network/volumes and cannot replace the relay/direct projects.
From the repository root:

```bash
sudo docker compose -f dist/qkdn-expiry/compose.json up -d --wait --wait-timeout 180
sudo python3 scripts/test_docker_https_expiry.py
```

The existing Ubuntu image is reused. Allow roughly 1–2 minutes after startup.
The script first verifies this is the dedicated short-TTL project, then pauses
generation, waits for old inventory to expire and resumes to obtain fresh keys.
One key is retrieved before expiry and compared. A second grant is allowed to
expire; actual authenticated SAE HTTPS retrieval must return 401 without keys,
and metadata auditing must show an expired grant with cleared material. With
generation paused and all pool material expired, allocation must return 503.
Generation resumes and fresh matched delivery must succeed. All SAE operations
verify PQC TLS; consuming requests are never automatically retried.

Only the expiry project's AB link is controlled; its generation is resumed during
cleanup. Avoid concurrent tests/SAE requests in that project. No keys are printed.
Other projects can remain running. Stop this extra deployment after testing:

```bash
sudo docker compose -f dist/qkdn-expiry/compose.json stop
```

To provision this project on a fresh checkout, choose a new output directory:

```bash
conda activate netSquid
export OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf"
python -m distributed_qkdn.deployment.docker_setup \
  --config distributed_qkdn/config/expiry_example.json --output dist/qkdn-expiry \
  --project qkdn-expiry --dashboard-port 18769
```

No new image build is needed when `qkdn-simulation:local` is already available.
This validates direct A–B HTTPS expiry; multi-hop relay expiry during forwarding
and clock-skew behavior remain separate scenarios.

## Isolated key/grant/reservation expiry

From the repository root:

```bash
sudo python3 scripts/test_docker_expiry.py
```

This runs production KM APIs in a temporary database inside a one-off Ubuntu
container from the prepared node-A service. It uses synthetic keys, a six-second
key/grant lifetime and a one-second reservation lifetime; it does not open or
change `/state`, live key pools, configured lifetimes, credentials or controller
policies. The container is removed afterward. No source refresh or image rebuild
is required when the existing prepared node-A bundle is present.

Checks: expired reservations become uncertain without releasing capacity; expired
keys cannot be allocated/reserved and clear material; expired grants reject
retrieval and clear material; expired/consumed tombstones persist across restart;
fresh local grants still work once. Capacity is reclaimed only when quarantined
keys subsequently expire. Allow about 6–10 seconds plus container startup.

The script validates local production API status/errors, not ETSI HTTP transport,
remote SAE identities or real BB84 generation. Those are separate checks; this
test alone does not establish end-to-end HTTPS expiry behavior. Override the
prepared project with `--compose PATH` if needed. No keys are printed.

## Direct A–B delivery deployment

A separate project supports adjacent SAE-A and SAE-B, without changing the relay
deployment. Provision a new output directory once (already prepared locally as
`dist/qkdn-direct`):

```bash
conda activate netSquid
export OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf"
python -m distributed_qkdn.deployment.docker_setup \
  --config distributed_qkdn/config/direct_example.json --output dist/qkdn-direct \
  --project qkdn-direct --dashboard-port 18768
```

From the repository root, start and test the prepared project:

```bash
sudo docker compose -f dist/qkdn-direct/compose.json up -d --wait --wait-timeout 180
sudo python3 scripts/test_docker_simulation.py \
  --compose dist/qkdn-direct/compose.json --direct-recovery
```

It uses the same Ubuntu image, isolated project-scoped volumes and bridge network,
new credentials, and http://127.0.0.1:18768. Both projects may run together. If the
shared image is unavailable, first run `sudo docker compose -f dist/qkdn-direct/compose.json build`.
Allow keys to accumulate before testing. The test temporarily replaces A with a
one-shot wrapper that discards B's successful prepare/commit reply over actual PQC
sockets. It verifies 503/no keys, waits through automatic recovery's grace period,
checks orphan retrieval is rejected and interrupted key states remain unavailable,
and confirms fresh matched delivery and one-time retrieval. Expect several minutes.
Avoid concurrent SAE allocations. Cleanup restores normal A. No key material is
printed. This models application-boundary acknowledgment loss, not packet loss.

For future source updates, stop only the direct project and run
`sudo python3 scripts/update_docker_sources.py --deployment dist/qkdn-direct`,
then restart it. Do not use `down -v` unless deliberately deleting its key state.

## Asymmetric inventory recovery

The scenario now chooses the newest mature paired keys, giving healthy controls
more remaining lifetime. Reconciliation prioritizes recent quarantine events
before the full available-inventory scan. This is especially relevant after large
load runs; update manager and node source snapshots together before retesting.

After refreshing bundle sources, run from the repository root:

```bash
sudo python3 scripts/test_docker_simulation.py --inventory-recovery
```

The test waits for two matched, available AB keys older than 70 seconds, stops B,
quarantines one copy through the production Store API in a temporary container,
then restarts B. It verifies A initially retained its available copy, waits for the
controller to quarantine that copy, and checks a healthy paired control key stayed
available. Fresh relay delivery must still succeed, with the target copies remaining
uncertain. It does not print keys or alter creation timestamps. Two local copies
remain quarantined intentionally. Avoid concurrent SAE requests during this test.
Keys must have at least five minutes of remaining lifetime when selected. Recovery
resets incident-link cursors on reported node boot changes; large pools or busy links
may still need a longer `--timeout 900`. No image rebuild is required.

## Update existing bundles for automatic reconciliation

From the repository root, stop containers and refresh their source snapshots:

```bash
sudo docker compose -f dist/qkdn-docker/compose.json down
sudo python3 scripts/update_docker_sources.py
sudo docker compose -f dist/qkdn-docker/compose.json up -d --wait --wait-timeout 180
```

Do not add `-v`: keep existing key state. No image rebuild is needed for this
Python change. The updater preserves bundle credentials and configuration; tar
archives remain their original snapshots. Recovery runs every 30 seconds with a
60-second safety grace and bounded scans; large inventories can take many sweeps.
Manager status includes `recovery` counters:

```bash
sudo docker compose -f dist/qkdn-docker/compose.json exec manager bash /bundle/admin.sh status
```

The worker quarantines old asymmetric available copies and retires ready grants
for uncertain relay transactions. It never restores uncertain keys to availability
or recovers a key already returned in a lost SAE response. Direct-link recovery
also retires ready orphan grants when the source journal is durably uncertain and
the complete peer plan matches, with a 60-second grace after first observation.
The current A–C SAE configuration exercises relay, not direct delivery. Direct
prepare/commit failure recovery is locally tested; Docker validation with adjacent
SAEs is still pending. The dashboard snapshot carries
recovery counters, also shown in the dashboard's Automatic recovery panel with
last completed/successful sweep times, failures and skipped busy links. A successful
sweep means no failures/skips in that bounded pass, not a full inventory audit.

After updating, verify automatic relay orphan retirement (allow several minutes):

```bash
sudo python3 scripts/test_docker_simulation.py --recovery
```

This injects the prepare/forward lost acknowledgments, waits for automatic retirement
of C's orphan grant, checks retrieval returns 401, and confirms all hop keys remain
consumed. The inventory comparison also has local tests for asymmetry, pagination,
active reservations, grace periods and offline peers.

For crashes immediately after remote relay commits:

```bash
sudo python3 scripts/test_docker_simulation.py --relay-crash
```

The prepare case SIGKILLs the temporary manager after C confirms preparation;
the forward case SIGKILLs temporary B after C commits its destination grant.
The test checks exit code 137, restores normal services, audits the persisted
controller/node outcomes and checks fresh relay delivery. In the prepare case it
also restarts A/B/C to exercise their independent recovery of prepared reservations.
It does not claim the manager automatically reconciles pending node reservations.
Do not issue concurrent SAE requests or run another fault test at the same time.
This deliberately consumes/quarantines inventory and briefly interrupts services.
No rebuild is required. Process SIGKILL is not a physical disk/power-loss test.

For deterministic inter-node relay acknowledgment failures, from the repository
root with all services running and sufficient paired keys:

```bash
sudo python3 scripts/test_docker_simulation.py --lost-ack
```

The test temporarily replaces the manager, then B, with one-shot test wrappers
using their existing bundle, DNS alias, credentials and state volume. After C
successfully commits and responds over real PQC sockets, the wrapper discards that
successful response at the caller. This models a lost acknowledgment at the
application boundary; it does not inject a packet loss or TLS failure. There are
no production fault flags or image changes. Avoid concurrent SAE allocations
during the test so they cannot trigger its one-shot fault.

Both prepare and forward cases must return HTTP 503 without keys, persist an
uncertain controller outcome, and leave the expected states on all three nodes.
The prepare case quarantines reserved copies. The forward case consumes all hop
copies and can leave a ready orphan grant at C, while A receives no grant. Fresh
relay delivery must then work without making the failed resources available.
The test restores normal services in cleanup; interrupted terminals may require
manual cleanup of the temporary Compose one-off container before restarting its
normal service. Do not start two processes against the same state volume.

This test consumes/quarantines real simulation inventory; run it on the test
deployment. It prints no key material. The dashboard may briefly disconnect while
the normal manager is replaced. Full relay power-failure/restart-window coverage
remains separate from these acknowledgment-failure tests.

For an automated check after startup and key generation, run from the repository
root:

```bash
sudo python3 scripts/test_docker_simulation.py
```

This checks PQC connectivity for all nodes, compares A/C relay keys in memory,
checks one-time retrieval, stops/starts B, then repeats the checks. It consumes
two application keys and preserves volumes. It prints no key material and never
automatically retries key-consuming requests. A failed allocation may require
waiting for inventory and explicitly rerunning. This covers graceful restart,
not crash recovery or every possible key reuse scenario.

For abrupt failure and deterministic interrupted-reservation testing:

```bash
sudo python3 scripts/test_docker_simulation.py --crash
```

This SIGKILLs B, opens its stopped state volume in a temporary container using the
production Store API, reserves one existing key, then SIGKILLs that helper. A
recovery helper verifies that reservation becomes uncertain and cannot be reserved
or consumed, then B starts and relay is tested again. One B pool key remains
quarantined by design. No images or bundles need rebuilding for this host script.
This injects a local transaction interruption; it does not simulate every relay
prepare/commit or lost-acknowledgment window. B is started during cleanup if a test
fails; always inspect `sudo docker compose -f compose.json ps` afterward.

Each manager/node container runs its own HAProxy and Python service. Containers
use a Compose bridge network and Docker DNS, with separate credentials and named
state volumes. SAE clients run as separate one-shot containers. No NetSquid
installation is required: the distributed BB84 worker uses the standard library.

All containers use the Ubuntu 24.04 image, including the dashboard proxy and SAE
clients. A multi-stage build compiles OpenSSL 3.5.8 and Python 3.12.16 linked to it
under `/opt`, preserving Ubuntu's system libraries. The first build compiles both
dependencies and takes longer than subsequent cached builds.

Prerequisites: Docker Engine with Compose v2 on the VM, plus the existing netSquid
environment for provisioning ML-DSA certificates. From the repository root:

```bash
conda activate netSquid
export OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf"
python -m distributed_qkdn.deployment.docker_setup \
  --config distributed_qkdn/config/relay_example.json --output dist/qkdn-docker
cd dist/qkdn-docker
sudo docker compose -f compose.json build
sudo docker compose -f compose.json up -d --wait --wait-timeout 180
sudo docker compose -f compose.json ps
sudo docker compose -f compose.json logs -f manager node-a node-b node-c
```

Output must be a new directory; skip provisioning if already generated. The image
build verifies OpenSSL >=3.5 and ML-DSA support; runtime preflight and network checks
verify the configured PQC policy. Certificates expire after 30 days by default.
The offline `authority/` directory is never mounted in a container or sent in the
image build context: `.dockerignore` restricts that context to the Dockerfile.

Dashboard: http://127.0.0.1:18767 on the VM. A separate Ubuntu HAProxy container forwards to
the manager's loopback viewer. RPC/ETSI/backend ports are not published to the VM;
authorized clients use the container network. Existing localhost processes can
coexist with this deployment. Do not start duplicate Compose projects with the
same dashboard host port.

```bash
sudo docker compose -f compose.json exec manager bash /bundle/admin.sh status
sudo docker compose -f compose.json exec node-a bash /bundle/check.sh --network
sudo docker compose -f compose.json exec manager bash /bundle/admin.sh control-link \
  --link-id BC --action configure \
  --parameters '{"loss_probability":0.1,"noise_probability":0.02}'
sudo docker compose -f compose.json run --rm sae-sae-a status --peer-sae SAE-C
sudo docker compose -f compose.json run --rm sae-sae-a get --peer-sae SAE-C
# Pass only the returned key_ID to the other SAE:
sudo docker compose -f compose.json run --rm sae-sae-c retrieve \
  --peer-sae SAE-A --key-id KEY_ID_FROM_MASTER
```

The last commands display key material on the terminal; do not capture it in shared
logs. Wait for both links to accumulate keys before requesting relay.

Exercise node loss and recovery, then inspect dashboard availability, link attempts,
and quarantined lifecycle records:

```bash
sudo docker compose -f compose.json stop node-b
sudo docker compose -f compose.json start node-b
sudo docker compose -f compose.json exec node-b bash /bundle/check.sh --network
sudo docker compose -f compose.json restart manager
sudo docker compose -f compose.json down
```

`down` preserves state volumes. Avoid `down -v` unless deliberately discarding all
stored keys/state. Start order is unrestricted; health checks may fail until peers
are ready. Docker tests network/process isolation on one kernel, not real WAN
latency or separate-machine failure. Automatic uncertain-key recovery remains
unfinished. Container execution has not been validated on a Docker daemon yet.
