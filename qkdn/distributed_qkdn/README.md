# Distributed QKDN implementation

Independent node/controller runtime with per-entity HAProxy, PQC transport, BB84
simulation, KMA/KSA, continuous generation, trusted relay, automatic conservative
recovery, telemetry and a dashboard. Docker deployments and distributed console
chat with persistent SAE workers are implemented alongside per-server tooling.

See [architecture, verified baseline and limitations](../docs/distributed_status.md)
for the current state, [chat operation](../docs/distributed_chat.md) for application
tests, and [regression suite](../docs/distributed_regression.md) for repeatable checks.

The network controller and nodes have independent activation commands. Starting
the controller does not start nodes; start each node on its own server (or in its
own terminal during localhost testing).

```text
distributed_qkdn/
├── manager/                 # Controller, generation, link control, relay routing, admin commands
│   ├── telemetry.py         # Public snapshot cache, freshness, sequence/restart tracking
│   └── dashboard/           # Local read-only HTTP server and static UI assets
├── node/
│   ├── service.py           # One node's composition and RPC dispatch
│   ├── control/             # Controller command enforcement and link gates
│   ├── quantum/             # BB84 sessions, reconstruction worker, postprocessing
│   ├── km/
│   │   ├── manager.py       # KM composition: KMA + KSA + KM control
│   │   ├── kma.py           # Acquisition and peer synchronization
│   │   ├── ksa.py           # SAE supply and grant operations
│   │   ├── control.py       # Local KM control/status
│   │   ├── store.py         # SQLite lifecycle and recovery
│   │   ├── delivery.py      # Direct inter-KM delivery transactions
│   │   ├── relay.py         # Trusted-hop reservations, pad consumption, and forwarding
│   │   └── recovery.py      # Controller-only metadata inspection and retirement
│   └── interfaces/          # ETSI 014 HTTPS server
├── clients/sae/             # Independent SAE HTTPS client and CLI
├── clients/chat/            # Console chat, persistent SAE adapter and application tests
├── config/                  # Global schema, example topology, KM/channel policies, OpenSSL
├── deployment/              # Per-server/SAE bundles, preflight, network checks, service units
├── common/                  # RPC, HTTP framing, process lifecycle, agreement persistence
│   └── security/            # PQC TLS verification and certificate identity loading
├── utils/                   # Per-deployment HAProxy and test-PKI utilities
└── tools/                   # Optional localhost deployment helper
```

The manager and SAE client do not import node implementation modules. Shared
infrastructure contains no QKD simulation or private key-store implementation.
The distributed package no longer imports the legacy simulator implementation.
The root command dispatcher and `launch.py` remain compatibility entry points;
the role packages below are preferred.

## Running the distributed deployment

Implemented: independent node/controller processes, one HAProxy per deployment,
mutual PQC TLS with peer authorization, node heartbeats, controller status queries,
and adjacent-node connectivity probes. Nodes instantiate KM with KMA, KSA, and KM
control and register configured link pools. Stage two adds controller-triggered
BB84 rounds, independent link sessions, separate RX reconstruction subprocesses,
and configurable loss/noise. Stage three adds synchronous KM components, durable
QKD-to-KMA ingestion, peer synchronization, lifecycle transitions, and local KSA
grant primitives. Stage four adds persistent controller-managed link modes and
live, versioned channel updates. Stage five adds direct-link remote SAE delivery
through ETSI HTTPS and KSA. Stage six adds controller-selected trusted-node relay
for nonadjacent SAE pairs. Stage seven adds authenticated node telemetry and a
live controller-local dashboard.
Established links now generate keys continuously while the manager is running;
`run-link` is an optional single-round diagnostic.

Run from the repository root using the existing OpenSSL 3.5-enabled environment:

```bash
conda activate netSquid
export OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf"
python -m distributed_qkdn.utils init-pki --config distributed_qkdn/config/example.json
```

The PKI command creates disposable two-day test certificates and refuses to
overwrite existing material. It requires the environment's `openssl` executable
to support ML-DSA-65. Example certificates use `gateway.local` as their TLS name;
production deployment requires provisioned identities and appropriate names.

**Upgrading from an earlier stage:** stop the launcher, then issue missing SAE
certificates under the existing test CA before restarting with the same state dir:

```bash
python -m distributed_qkdn.utils add-sae-identities --config distributed_qkdn/config/example.json
```

This command preserves existing identities and is a no-op for already provisioned
SAEs. It requires the test CA private key and does not renew expired node/CA
certificates. Do not rerun `init-pki` against an existing PKI directory.

Activate the **network controller** in its own terminal:

```bash
python -m distributed_qkdn.manager --config distributed_qkdn/config/example.json --state-dir distributed_qkdn/.state/runtime
```

Activate **node A** in another terminal, with the same environment variables:

```bash
python -m distributed_qkdn.node --node-id A --config distributed_qkdn/config/example.json --state-dir distributed_qkdn/.state/runtime
```

Activate **node B** in a third terminal:

```bash
python -m distributed_qkdn.node --node-id B --config distributed_qkdn/config/example.json --state-dir distributed_qkdn/.state/runtime
```

Each activation starts only that deployment and its own HAProxy. Ctrl-C stops
only that deployment. Reuse the existing state directory to retain key databases
and link-control journals. The example config moved into `config/`, but its PKI
path still resolves to `distributed_qkdn/.state/pki`, preserving previous data.

For convenience, an optional helper starts all localhost deployments and
supervises their processes. It is separate from controller activation:

```bash
python -m distributed_qkdn.tools.local_deployment --config distributed_qkdn/config/example.json --state-dir distributed_qkdn/.state/runtime
```

Use either the helper or individual activation commands, not both simultaneously.

In another terminal with the same environment:

```bash
python -m distributed_qkdn.manager status --config distributed_qkdn/config/example.json
python -m distributed_qkdn.manager ping --config distributed_qkdn/config/example.json --node-id A --peer B
python -m distributed_qkdn.manager run-link --config distributed_qkdn/config/example.json --link-id AB
python -m distributed_qkdn.manager status --config distributed_qkdn/config/example.json
```

Status includes actual negotiated TLS evidence. Heartbeats carry process boot
identities, sequence numbers, and public node snapshots. The controller classifies
unknown, online, stale, and offline nodes using its own monotonic receipt clock.
Backend listeners bind only to loopback.

To start deployments individually, use `python -m distributed_qkdn.manager`
or `python -m distributed_qkdn.node --node-id A`, with the same `--config` and
`--state-dir` options. Each starts its own HAProxy. Use individual commands for
separate servers. The current shared configuration validates listener collisions
for the localhost deployment, so keep globally distinct ports for this stage.
Provision only each host's own private key plus the CA and peer certificates;
do not copy the full generated test PKI across servers.

Verification:

```bash
QKDN_DISTRIBUTED_INTEGRATION=1 python -m pytest -q tests/test_distributed_foundation.py tests/test_distributed_bb84.py tests/test_distributed_km.py tests/test_distributed_control.py tests/test_distributed_delivery.py tests/test_distributed_structure.py tests/test_distributed_generation.py tests/test_distributed_relay.py tests/test_distributed_dashboard.py tests/test_distributed_reconciliation.py
```

The integration test starts real services/proxies, checks PQC negotiation and
adjacent-node traffic, rejects unauthorized status calls, and restarts a node
while its peer and controller remain running.

### Stage-two behavior and limits

`run-link` requests one round through the controller's HAProxy. The controller
arms RX, then instructs TX. Each endpoint independently performs its part of
sifting, QBER estimation, interactive parity reconciliation, verification, and Toeplitz
privacy amplification. Bidirectional key-confirmation tags check agreement;
raw keys never appear in RPC responses or status. Different links can run
concurrently; each link permits one active round.

RX's reconstruction subprocess chooses and locks measurement bases before TX
preparation descriptors arrive. Preparation bit/basis pairs encode X then H
operations on an initial zero state. The trusted ingress dispatcher forwards
descriptors to the worker; it necessarily handles their bytes and is part of the
trusted simulation machinery. BB84 postprocessing receives only measured results.
No protection against a server administrator or compromised dispatcher is claimed.

The optional per-link `bb84` object configures `raw_bits`, `output_bits`,
`raw_rate_bps`, `delay_seconds`, `loss_probability`, `noise_model`,
`noise_probability`, `sample_fraction`, `qber_threshold`, `estimation_margin`,
and `privacy_margin_bits`. Noise models are `bit_flip`, `phase_flip`, and
`depolarizing`; the last applies a uniformly chosen X/Y/Z error with the configured
probability. Loss discards detections. Timing is batch-level, with transmission
time plus propagation delay limited to one second for the current RPC deadlines.
Use the stage-four controller commands below to change parameters without restart.

Successful output is handed to local KMA and synchronized with the peer as
described below. Isolated BB84 tests without KMA retain a bounded in-memory module
buffer. The entropy calculation is heuristic, not a finite-key security proof.
Reconciliation uses a bounded Cascade-style research variant: shuffled block
partitions, batched parity queries, binary searches, and look-back across earlier
partitions. It supports multiple errors in the same former seven-bit block,
replacing the old single-error Hamming step. RX requests only public parities;
TX never sends its remaining key bits or a corrected key to RX. Independent
verification remains mandatory before privacy amplification.

Privacy accounting uses the actual number of transmitted parity queries instead
of a fixed three-bit disclosure per seven retained bits. The heuristic charges
two bits per query (TX parity and RX decision), 384 bits for verification and
key confirmations, eight bits for bounded verification decisions, and the
configured privacy margin. Both endpoints check this budget independently.
No padding/truncation to seven-bit blocks is needed. The approach is inspired by
[Cascade reconciliation](https://arxiv.org/abs/1407.3257), but is not a complete
implementation of that paper or a composable finite-key security calculation.

Low QBER such as 1.23% should normally yield a 256-bit output with the default
4096 raw qubits and modest loss. Finite sampling, excessive loss, exhausted
disclosure budget, verification failure, or transport errors can still abort an
individual round. The 11% sampled-QBER threshold is an abort ceiling, not a
guarantee that every smaller finite batch has enough entropy for its output size.
Specific peer abort codes are preserved at TX and RX, rather than overwritten
with `round_failed` or `peer_abort`. Telemetry includes parity disclosure,
corrected-bit count, and remaining heuristic entropy budget; the dashboard link
row tooltip shows those metrics.

After upgrading reconciliation, restart the manager and all nodes together with
their existing state directories. Do not mix old Hamming and new parity-protocol
nodes. Existing stored keys, certificates, and channel configuration are retained.
Rounds have a 15-second deadline; idle expired workers are terminated. Session
history is persistent when KMA is attached. Durable replay tombstones are retained
on disk without the former 10,000-round limit; in-memory standalone test sessions
retain their bounded history. Database metadata/audit history therefore grows
over time independently of the key-material capacity.

### Stage three: durable KM

Each node stores its KM database at `<state-dir>/<node-id>/km.sqlite3`. Keep the
same state directory across launches to retain keys and replay history. A file
lock prevents two processes from owning the same database. The node instantiates
new synchronous KMA, KSA, and KM control components; it no longer composes the
legacy simulator's asynchronous KM agents.

After a round, each QKD module passes its local key, origin identifiers,
configuration version, quality metadata, and output length to KMA. KMA adds
creation/expiry times and enforces per-link capacity. TX initiates peer preparation
using a context-bound 128-bit HMAC proof, then activates the RX and local records.
Raw key material is never sent to the controller or through cooperation RPC.
The heuristic entropy budget includes this additional confirmation disclosure.

Lifecycle states are `candidate`, `prepared`, `available`, `reserved`, `consumed`,
`uncertain`, and `expired`. SQLite transactions and an audit journal persist
transitions. Reservation conflicts fail; consumption returns material locally
only once. Expired reservations become uncertain rather than reusable.
On restart, candidates, prepared keys, and reservations become uncertain. Available
keys remain available; consumed keys remain consumed. Persistent round IDs prevent
old sessions from being rearmed after restart.

Synchronization is deliberately conservative, not an atomic commit across servers.
A lost activation acknowledgment can leave RX available while TX is uncertain;
no retry resurrects the uncertain TX record. A lost BB84 commit acknowledgment can
leave an RX-only candidate. Future SAE/relay transactions must reserve and validate
both endpoints; a local available count alone does not guarantee paired supply.
Automatic conservative reconciliation now runs every 30 seconds. The controller
compares exact key IDs in bounded pages at round boundaries. Available keys older
than 60 seconds whose peer copy is missing, uncertain, consumed or expired become
uncertain locally. Offline peers, recent keys and active peer reservations are not
treated as evidence of loss. Uncertain keys are never promoted or reclaimed.
The controller also revisits durable uncertain relay journals older than 60 seconds,
using a pending-only index rebuilt at startup. Completed workload journals do not
consume recovery pages. Successful retirement acknowledgments from every route
node create a durable marker under `relays/recovered/`; unavailable peers remain
pending for a later sweep. Completion markers preserve the original relay journal
timestamps and do not change key/grant states back to available. The controller
quarantines remaining relay reservations and retires ready relay grants by clearing
their material. Delivered grants and consumed hop keys retain their terminal states.
Direct-delivery recovery pages source journals that are durably uncertain, waits
60 seconds after first observation, and retires matching peer transactions using
their complete journaled plans. It quarantines outstanding reservations and clears
ready orphan grants; consumed keys and delivered grants remain terminal. A committed
source is never inferred uncertain from a target-only record. Recovery does not
restore lost SAE responses. Counters are exposed in manager status and snapshot metadata;
counters/cursors reset on restart, while lifecycle changes and relay journals persist.
The dashboard's Automatic recovery panel shows these counters, sweep health,
skipped links, and last completed/successful sweep times. Successful bounded sweeps
do not establish that the complete inventory has been inspected.

KSA provides local atomic grant creation from a reserved key and one-time retrieval
bound to the grant's SAE pair. Grants survive restart, expire, and cannot be
retrieved twice. Stage five adds certificate-authorized delivery and cross-node
grant coordination on this local grant boundary.

The default per-link key-material capacity is 20 MB (160,000,000 bits), or
625,000 keys of 256 bits. Database metadata and KSA grants are additional storage.
The optional deployment-level `km` object sets `capacity_bits` (per link),
`key_ttl_seconds`, and `reservation_ttl_seconds`. `status` exposes KMA counts/bits
by lifecycle state and KSA grant counts, without secrets. Successful `run-link`
results include `kma_state`; module `candidate_count` is zero after handoff.

Databases use restrictive local file permissions but contain plaintext simulation
keys. Removing a field does not securely erase historical SQLite pages. The expiry
policy uses wall-clock time and assumes the host clock is maintained correctly.

### Stage four: link control and dynamic channel configuration

From the repository root, in the environment with `OPENSSL_CONF` set:

```bash
python -m distributed_qkdn.manager control-link --config distributed_qkdn/config/example.json --link-id AB --action pause
python -m distributed_qkdn.manager control-link --config distributed_qkdn/config/example.json --link-id AB --action configure --parameters '{"loss_probability":0.05,"noise_model":"bit_flip","noise_probability":0.001}'
python -m distributed_qkdn.manager control-link --config distributed_qkdn/config/example.json --link-id AB --action resume
python -m distributed_qkdn.manager run-link --config distributed_qkdn/config/example.json --link-id AB
```

Actions are `establish`, `pause`, `resume`, `stop`, `configure`, and `reconcile`.
Pause/stop block new rounds and retain existing KM keys. Resume requires an
established link; after stop, use establish. Commands get priority over the next
automatic round and wait up to six seconds for an active operation to finish.
Another pending command on the same link returns busy. Configured links initially
start enabled, and establish/resume enables continuous generation.

The controller validates parameter patches, journals a proposal, then sends
prepare, activate, and release to both endpoints. Each command increments the
configuration version. Prepare blocks rounds, activation applies parameters while
keeping that block, and release enables the agreed mode. Before every new round,
the controller checks that both endpoint records match its own. Round authorization
also carries the configuration version and parameter digest; classical exchanges
carry the version, and KMA origin metadata records it.

Control records are durably written under each deployment's `links/` state
directory. Keep the same state directory for both controller and nodes. Once
created, journaled parameters take precedence over bootstrap settings in
`example.json`; change them through `control-link --action configure`.

If an endpoint disconnects or an acknowledgment is lost during an update, the
controller retains its pending proposal and refuses new rounds on that link.
Recover the endpoint and run:

```bash
python -m distributed_qkdn.manager control-link --config distributed_qkdn/config/example.json --link-id AB --action reconcile
```

Reconciliation replays the same proposal idempotently, including after process
restart. It does not roll back to an unverified older version. Independent links
continue operating. If a node's control journal has been deleted or replaced with
an incompatible version, recovery fails closed; arbitrary version jumps and force
resets are intentionally unsupported. `status` shows endpoint `link_control` and
controller `desired_links`, including pending proposals, mode, version, and channel
parameters. It also shows observed detection/QBER results from the last round.

### Continuous generation

With the example configuration, starting the manager and nodes is enough to begin
BB84 rounds on each running link. The manager owns one worker thread per link.
Nodes remain independent processes, and all controller/protocol exchanges still
use PQC sockets through the destination HAProxy. Starting nodes before the manager
is safe; starting the manager first causes workers to back off until nodes respond.

The deployment-level `generation` settings are:

```json
"generation": {
  "enabled": true,
  "target_bits": 144000000,
  "resume_bits": 128000000,
  "round_interval_seconds": 0.1,
  "poll_seconds": 1,
  "retry_seconds": 1
}
```

The default target is 90% of per-link capacity, with an 80% refill threshold.
For the 20 MB pools, these are 18 MB and 16 MB. A worker stops before the next
whole output block would exceed the target at either endpoint. Once both pools
fall to the refill threshold, generation resumes. Capacity checks include
candidate, prepared, reserved, and uncertain keys as well as available keys.
Asymmetric/full pools wait rather than overfilling the fuller endpoint.

SAE consumption and key expiry create room automatically. Failed BB84 rounds and
offline endpoints use the retry delay; incomplete configuration agreements block
generation until reconciled. Pause, stop, and dynamic channel updates apply at
round boundaries. Manager shutdown finishes current work without starting new
rounds; restarting it restores journaled link modes and checks current inventories.
Existing key pools and SAE services remain on their nodes.

`manager status` includes per-link generation state, attempts, completions,
failed-round counts, and the last pool observations. Counters reset on manager
restart. Generation-policy changes require a manager restart; link channel
changes still use the live `control-link configure` command.

Set `generation.enabled` to `false` and restart the manager for strictly manual
single-round testing. `run-link` remains available with continuous generation
enabled, waits for a round boundary, and may add one diagnostic block beyond the
target while still respecting the KMA's hard capacity limit.

### Stage five: remote SAE key delivery

Each node has `etsi_port` and `etsi_backend_port` settings. The same per-node
HAProxy has a separate TCP passthrough listener for ETSI HTTPS. RPC services accept
node/controller identities; HTTPS services accept only SAEs bound to that KME.
Configuration `saes` entries bind each certificate identity to its node and list
permitted remote SAE peers. Permissions must be reciprocal. Provision only an
SAE's own private key, the CA, and its target KME certificate on a remote client;
the shared local test PKI is a deployment convenience.

The supported profile follows [ETSI GS QKD 014 V1.1.1](https://www.etsi.org/deliver/etsi_gs/QKD/001_099/014/01.01.01_60/gs_qkd014v010101p.pdf):

- `GET /api/v1/keys/{slave_SAE_ID}/status`
- `GET` or `POST /api/v1/keys/{slave_SAE_ID}/enc_keys`
- `GET` or `POST /api/v1/keys/{master_SAE_ID}/dec_keys`

Requests support 1–16 keys of exactly 256 bits. POST retrieval takes
`{"key_IDs":[{"key_ID":"UUID"}]}`; GET retrieval accepts one `key_ID` query.
Key values are base64 encoded. Multicast and mandatory extensions are rejected;
optional extension lists are accepted and ignored. This is a bounded profile,
not a claim of complete conformance. HTTP uses one request per connection and
rejects chunked bodies, duplicate fields, and oversized messages.

With the deployment running, generate at least one successful BB84 round and use
independent client processes:

```bash
python -m distributed_qkdn.clients.sae status --config distributed_qkdn/config/example.json --sae-id SAE-A --peer-sae SAE-B
python -m distributed_qkdn.clients.sae get --config distributed_qkdn/config/example.json --sae-id SAE-A --peer-sae SAE-B --output distributed_qkdn/.state/master-key.json
# Pass only the key_ID (not the key value) to the remote SAE:
qkd_key_id=$(python -c 'import json; print(json.load(open("distributed_qkdn/.state/master-key.json"))["result"]["keys"][0]["key_ID"])')
python -m distributed_qkdn.clients.sae retrieve --config distributed_qkdn/config/example.json --sae-id SAE-B --peer-sae SAE-A --key-id "$qkd_key_id" --output distributed_qkdn/.state/slave-key.json
```

Output paths must be new: clients reserve a private mode-0600 file before making
the request and refuse overwrite. Without `--output`, keys are printed to stdout.
Use different filenames for subsequent requests. The two output files contain the
same key and key ID; local and remote negotiated TLS evidence differs.

KSA authorizes the SAE pair, reserves local keys, and asks the peer KME to reserve
the corresponding copies over PQC RPC. Both endpoints create durable grants and
consume their link copies. Only after the peer commit acknowledgment does the
source commit and return the master's keys. No key material crosses inter-KM RPC.
Each grant is retrieved once; a batch retrieval validates all IDs before consuming
any grant. Requests are never automatically retried. A lost peer acknowledgment
can leave an orphaned destination grant while source reservations are quarantined;
a lost HTTPS response can lose access to a grant already marked delivered.

Peer prepare/commit replay is bound to the complete persisted plan and is
idempotent; conflicting replay fails. Pending transactions and reservations are
quarantined on restart. Ready destination grants survive restart. Timestamps assume
roughly synchronized host clocks; a one-second expiry margin accommodates normal
endpoint creation-time differences, not arbitrary clock skew.

Direct allocation uses a single link for each batch; nonadjacent pairs use the
controller relay described below. Reported stored-key counts are local inventory, not a guarantee of
peer availability. Insufficient/asymmetric resources fail closed with HTTP 503;
invalid requests return 400 and unauthorized/unavailable grants return 401.
`status` shows KSA grant counts and per-node SAE request counters/recent outcomes,
never key material. Request metrics are in memory and reset on node restart.

### Stage six: controller-directed trusted relay

The separate `config/relay_example.json` defines A–B–C, with SAE-A on A and SAE-C
on C. It uses distinct localhost ports, PKI, and runtime storage from the two-node
example. For a first-time relay demo, provision its test identities:

```bash
python -m distributed_qkdn.utils init-pki --config distributed_qkdn/config/relay_example.json
```

Start the controller and each node in separate terminals, with the same activated
environment and `OPENSSL_CONF` as before:

```bash
python -m distributed_qkdn.manager --config distributed_qkdn/config/relay_example.json --state-dir distributed_qkdn/.state/relay-runtime
python -m distributed_qkdn.node --node-id A --config distributed_qkdn/config/relay_example.json --state-dir distributed_qkdn/.state/relay-runtime
python -m distributed_qkdn.node --node-id B --config distributed_qkdn/config/relay_example.json --state-dir distributed_qkdn/.state/relay-runtime
python -m distributed_qkdn.node --node-id C --config distributed_qkdn/config/relay_example.json --state-dir distributed_qkdn/.state/relay-runtime
```

Continuous generation fills both link pools. This demo uses a small 4096-bit
generation target and a 2048-bit refill threshold for quick observation; each
pool retains the 20 MB hard capacity. Wait until A–B has at least two available
256-bit keys and B–C has at least one, then use the regular SAE API:

```bash
python -m distributed_qkdn.manager status --config distributed_qkdn/config/relay_example.json
python -m distributed_qkdn.clients.sae get --config distributed_qkdn/config/relay_example.json --sae-id SAE-A --peer-sae SAE-C --output distributed_qkdn/.state/relay-master.json
qkd_relay_id=$(python -c 'import json; print(json.load(open("distributed_qkdn/.state/relay-master.json"))["result"]["keys"][0]["key_ID"])')
python -m distributed_qkdn.clients.sae retrieve --config distributed_qkdn/config/relay_example.json --sae-id SAE-C --peer-sae SAE-A --key-id "$qkd_relay_id" --output distributed_qkdn/.state/relay-slave.json
```

KSA sends demand to the controller without selecting a route itself. The controller
checks SAE bindings and enumerates bounded loop-free routes, preferring fewer
hops. It queries both endpoint inventories for each candidate hop and selects
matching available IDs. Stopped links and incomplete configuration agreements are
excluded. Planning is bounded to eight nodes, 64 completed candidate routes,
2048 expansions, and 128 inventory IDs per endpoint/link; it is not an optimal
or exhaustive resource search. A different feasible path can be selected before
preparation when another path lacks paired inventory.

The controller journals the plan and prepares every participant over PQC RPC.
Nodes independently validate route membership, predecessor identities, SAE
bindings, output IDs, expiry, and local reservations. Inventory remains advisory:
a concurrent allocation can win, in which case preparation fails conservatively.
There is no automatic route switch after a possibly executed mutation.

For each 256-bit output, the first edge supplies two distinct QKD blocks: one
endpoint-key seed and one one-time pad. Each later edge supplies one pad. Both
copies are consumed at every edge. The source XORs the seed with its first pad;
each trusted intermediate decrypts and re-encrypts with its next pad. The final
KSA records its grant before acknowledging the hop chain, and only then does the
source KSA create its grant and return the master's key. The controller sees
route/key identifiers and transaction state, never plaintext keys or ciphertext
payloads. Key-bearing messages follow only the selected adjacent-hop sequence
through each destination's HAProxy.

For A–B–C, one output consumes two distinct blocks on A–B and one on B–C: six
local copies in total. B receives no SAE grant, but learns the relayed secret
while forwarding and must be trusted. This is a research trusted-node model;
simulated QKD entropy and PQC TLS do not establish information-theoretic security.

Node SQLite journals bind each transaction to its plan and forwarding digest.
Completed identical forwarding replay acknowledges without consuming another pad;
conflicting replay fails. Prepared/in-flight states become uncertain after a node
restart. Controller restart marks incomplete plans uncertain and never silently
re-executes them. Failed participants retain consumed states; unused reservations
are quarantined or time out to uncertain. A lost final acknowledgment can leave
an orphaned destination grant until expiry. No distributed rollback or guaranteed
delivery across crashes is claimed. Journals are bounded to 10,000 controller
transactions and 100,000 transactions per node.

Manager and node `status` responses include relay plans, route IDs, and durable
outcomes without secrets. Nonadjacent ETSI status reports zero pre-stored link
keys at the source for that pair; relay keys are established on demand. Direct
pairs keep the existing direct path; depleted direct allocations do not
automatically fall back to a relay path in this milestone.

### Stage seven: controller dashboard and telemetry

Restart both the manager and nodes after upgrading: heartbeat payloads now include
sequenced public snapshots. No PKI or database replacement is needed. The manager
starts its dashboard automatically when enabled in global configuration:

```json
"dashboard": {
  "enabled": true,
  "port": 8766,
  "telemetry_interval_seconds": 1,
  "stale_after_seconds": 4,
  "offline_after_seconds": 12
}
```

Open **http://127.0.0.1:8766** on the controller host for the two-node example, or
**http://127.0.0.1:8767** for the relay example. The address is printed at controller
startup and included as `dashboard_url` in manager status. Existing custom
configurations without a `dashboard` section keep the viewer disabled; telemetry
still operates with the default timing. Listener/timing changes require restart.

The browser viewer is loopback-only HTTP and read-only. Remote node reports still
travel over authenticated PQC RPC through the controller HAProxy; the browser does
not connect directly to nodes. No remote/public dashboard listener, credentials,
or mutation endpoints are added. Continue using the authenticated manager CLI for
link commands and configuration changes.

The dashboard provides:

- A topology map with selectable node focus, report health, and latest relay route.
- Node HAProxy status, report age, boot identity, sequence gaps/restarts, and
  negotiated controller-connection TLS evidence.
- Link mode and configuration versions at controller/endpoints; configured
  loss/noise and observed detections, QBER, round outcomes, and abort reasons.
- Continuous-generation state, verified/failed rounds, and generated-key rate.
  Rate uses differences in verified output-bit counters over the browser's last
  60 samples, not a predicted channel rate.
- Per-link KMA lifecycle counts (one row per link), occupied capacity, and bounded
  available-key history. Capacity includes uncertain/reserved resources.
- KSA grant states, SAE request counts and recent outcomes, and durable relay
  route/state with exact planned hop consumption.

Nodes periodically send full snapshots, not a guaranteed event stream. A boot ID
separates node incarnations; increasing sequence numbers reject duplicate or
out-of-order reports and reveal missed samples. Repeated snapshots restore a
complete current view after a gap. The controller retains 120 history samples
per node, resetting history on node restart, and remembers 32 prior boot IDs to
reject late reports from those incarnations. Cache/history/counters reset with
the manager; persistent KM and relay journals remain on their owning deployments.

A node with no report is unknown. Reports become stale at four seconds and offline
at twelve seconds by default. These are report-freshness states, not proof that a
process has stopped. Last-known values remain visible and dimmed when unhealthy;
summary key totals count each link once using the smaller last-reported endpoint
available-bit count. This count is conservative inventory, not proof of matching
key IDs. Equal endpoint counts appear once; differences and missing peer reports
are shown explicitly in the same link row. Capacity remains per endpoint. If the browser
loses the controller, an error banner marks the view frozen. Observations may lag
active BB84 rounds or reflect a prior configuration version; both versions are
shown for that reason.

Telemetry is an allowlisted public projection. Raw key material, preparation bits
and bases, operations, private keys, proofs, and relay ciphertext are excluded.
The dashboard JSON API (`GET /api/snapshot`) reads only the controller cache and
local controller state. It never queries another node's store or exposes a key
retrieval route. HTTP and process integration are tested; automated browser visual
QA was unavailable in this environment.

## Deployment architecture

- One independent node deployment per server; initially run separate processes
  on localhost with distinct ports.
- Each node has its own HAProxy, KM (KMA, KSA, and KM control), local database,
  ETSI GS QKD 014 service, and independent QKD sessions for its attached links.
- The controller orchestrates links, policies, dynamic configuration, and relay
  routes. Its dashboard consumes node telemetry rather than shared Python objects.
- Blocking sockets and bounded connection-worker threads handle network I/O.
  Heartbeats use a dedicated thread; subprocess supervision uses blocking process
  APIs. The distributed runtime has no asynchronous event loop or central
  simulation scheduler. KM operations use synchronous transactional interfaces.

## Transport

Relay admission allows at most eight active/waiting requests, with a two-second
bounded wait before transaction creation. Admission failures never reserve keys.
ETSI failures include allowlisted public codes for load-test diagnostics; raw peer
exception text remains hidden. Started/uncertain transactions are never retried.
Allocation also skips link keys without sufficient remaining grant lifetime:
30 seconds by default, scaled to one third of short configured key lifetimes.
A one-second skew allowance is applied before selecting keys. Filtering precedes
bounded relay inventory pages so nearly expired oldest records do not hide fresh
material. This does not extend key expiry or guarantee retrieval after arbitrary
client delays. Failed relay retrieval tests audit only destination grant metadata
to distinguish expiry, prior delivery, quarantine, absence and SAE-pair mismatch.

All remote socket connections enter through the destination deployment's HAProxy.
Use TCP TLS passthrough: backend services terminate and verify mutual PQC TLS.
Cover BB84 classical traffic, private quantum simulation messages, inter-KM
synchronization and relay, controller commands, and ETSI HTTPS delivery.
Controller-bound telemetry enters through a controller-side HAProxy.

Outbound connections target the remote proxy directly; they need not pass through
the source proxy. Local KM calls and quantum-worker IPC remain private.

## Quantum and BB84 sessions

Each link has independent session state, randomness, counters, qubit records,
timeouts, channel parameters, and key-pool identity.

1. TX chooses private bits and bases and constructs preparation operations.
2. RX independently selects and locks measurement bases for the batch.
3. TX sends preparation instructions over the protected simulation channel.
4. RX's trusted quantum worker reconstructs states, applies channel loss/noise,
   and performs measurements.
5. RX's participant logic receives only detection results and measurement outcomes.
6. After measurement closes, endpoints exchange classical messages for sifting,
   QBER estimation, reconciliation, verification, and privacy amplification.
7. Each endpoint independently derives its key and confirms the round outcome.

Use separate local quantum-worker processes to isolate preparation instructions
from participant logic. These are trusted simulation components; this isolation
does not hide instructions from the server administrator. Reject duplicate qubit
consumption and messages from old sessions. Never log private preparation data.

## KM responsibilities

- QKD modules pass successful local key results to KMA, including agreed key ID,
  link/session/round IDs, configuration version, creation time, length, and quality
  metadata. Aborted rounds produce no usable keys.
- KMA acquires and synchronizes keys, manages link pools and lifecycle, and
  reserves/consumes resources for controller-authorized relay.
- KSA handles SAE authorization, application-key grants, retrieval by key ID,
  and delivery/expiry rules. ETSI HTTP adapters dispatch requests to KSA.
- KM control coordinates KMA and KSA under controller policy.
- Intermediate relay nodes do not grant relayed keys to their local SAEs.
- Controller and dashboard receive metadata, never raw key material.

## Configuration and recovery

Versioned configuration describes identities, bind/advertised addresses, proxy
listeners, backend ports, certificates, SAE permissions, topology, TX/RX roles,
channel models, BB84 parameters, pool policies, and database paths.

Support per-link loss, noise model/strength, propagation delay, and transmission
rate. Controller updates are validated by both endpoints and activated at an
agreed round boundary. Each round records its configuration version. Pause an
affected link if endpoints cannot agree; unrelated links continue independently.

Persist KMA lifecycle states, KSA grants, reservations, command outcomes, and
relay transactions in node-local SQLite databases. Consumed keys stay consumed;
uncertain keys remain unavailable. Use request IDs, session identities, deadlines,
and idempotent operations to handle retries and restarts safely.

## Multi-server deployment tooling

See [deployment/README.md](deployment/README.md) for per-server archives, isolated
private keys, host/SAN configuration, startup/preflight, network verification,
and optional systemd user units. Prepare with the current operator settings:

```bash
python -m distributed_qkdn.deployment prepare --config distributed_qkdn/config/relay_example.json --output dist/qkdn-multiserver --days 30
```

Current loopback addresses are preserved and listed in the generated manifest.
Set routable host addresses in an operator topology before using bundles on real
separate machines. Repeated ports are supported on distinct declared servers.
The bundles use fresh deployment credentials/state; existing local runtime state
is not copied or overwritten. Local isolated-bundle validation is automated;
actual multi-host network validation still requires the server addresses/hosts.

## Milestones

1. Deployment foundation: configuration, node/controller entry points, per-node
   and controller HAProxy instances, configurable PQC socket transport.
2. Distributed BB84: separate TX/RX workers and quantum reconstruction workers;
   test isolated concurrent links, measurement ordering, loss, noise, and aborts.
3. KM integration: QKD-to-KMA ingestion, peer synchronization, KMA/KSA persistence,
   and lifecycle recovery without key reuse.
4. Dynamic control: link establishment/pause/resume/stop and versioned channel
   updates, including interrupted-update recovery.
5. SAE delivery: remote ETSI 014 through each node's proxy into KSA; verify matched
   authorized delivery and grant recovery.
6. Controller-directed relay: three-node route selection, local reservations,
   exact hop consumption, KSA endpoint grants, and failure recovery.
7. Telemetry dashboard: node/proxy health, stale reports, BB84 progress, configured
   versus observed channel behavior, KMA pools, KSA requests/grants, and relay status.
8. Multi-server validation: deployment tooling and instructions; run the same
   scenario across servers using endpoint/certificate configuration changes.

First end-to-end target: two independent localhost nodes, each with its own
HAProxy, one controller, isolated BB84 workers, configurable loss/noise, and
matching keys delivered to both local KMAs. Integration checks must launch real
processes and exercise sockets, including disconnect and restart scenarios.

### One-command localhost relay simulation

```bash
conda activate netSquid
bash scripts/run_local_simulation.sh
```

The wrapper defaults to `distributed_qkdn/config/relay_example.json` and persistent
state in `distributed_qkdn/.state/relay-runtime`. It starts the manager and nodes
A/B/C through the existing local deployment supervisor. With the supplied relay
configuration, generation starts automatically and the dashboard is at
http://127.0.0.1:8767. Relay itself remains request-driven. Ctrl-C stops the deployments.

Missing test PKI is generated; existing certificates and state are preserved.
Expired certificates cause a clear startup error rather than automatic replacement.
Do not run this alongside deployments already using the same ports/state.
Optional arguments: `--config FILE --state-dir DIR`; relative paths are resolved
against the repository root. The wrapper can invoke `conda run -n netSquid` when
conda is available but the environment is not yet active.
