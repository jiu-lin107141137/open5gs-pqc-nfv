# Distributed QKD console chat

## Dynamic channel changes during chat

Close other chat/test processes. Refresh the main Docker source snapshots for
the added public aborted-round QBER/detection telemetry:

```bash
sudo docker compose -f dist/qkdn-docker/compose.json down
sudo python3 scripts/update_docker_sources.py
sudo docker compose -f dist/qkdn-docker/compose.json up -d --wait --wait-timeout 180
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh check-channel-update \
  --bundle dist/qkdn-chat --persistent-sae
```

The test changes only AB through authenticated controller commands while bounded
background chat attempts run. It checks exact manager/A/B agreement and increasing
configuration versions, then runs a distinct diagnostic round for each condition:

- 25% loss and zero noise: observed detections between 60–90% and an available key.
- Zero loss and 100% bit-flip noise: measured QBER above the test's 11% threshold,
  an aborted round and no KMA key record at either endpoint for that session.
- 100% loss: zero detected bits, an aborted round and no KMA key record.

Chat can continue using buffered keys even while new rounds fail; the test does
not require SAE failure merely because the channel is impaired. It records
acknowledged/observed messages separately and never retries failed messages.

Original parameters are saved to a private metadata-only
`channel-check-original-<unique>.json` in the chat bundle root before any changes.
Normal failure/Ctrl+C cleanup reconciles a pending update if necessary and restores
those parameters using a new version; it never rolls the version counter backward.
Three new diagnostic rounds after restoration must include a usable key, then fresh
chat must work both ways. Original running/healthy link settings, at least 4096 raw
bits and at most 256 output bits are required. No image rebuild is needed.

Killing the host test with SIGKILL can prevent restoration; keep the saved policy
snapshot and inspect link state before continuing. No raw key material or qubit
preparations are saved or printed. This Docker scenario passed in an operator run:
all channel phases and restoration passed, with 12/12 chat messages acknowledged
and observed. Local tests also cover metrics, agreement and restoration paths.

## Controller restart during chat traffic

Close interactive clients and other tests; keep the main relay project running:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh check-controller-restart \
  --bundle dist/qkdn-chat --persistent-sae
```

The check first delivers a baseline message, then submits eight unique messages
with two sending threads and stops the manager as key allocation begins. It counts
acknowledgments and observed receipts separately: an unacknowledged message may
have reached its peer. No failed message is retried. A separate new request while
the manager is stopped must fail without delivering its probe. Existing keys are
not cached by this application, so this probe needs controller-authorized relay.

After restoring the manager and reattaching the dashboard proxy, the check verifies
the manager boot changed, node boots did not, and durable link control records
match their initial values. Fresh bidirectional chat must work; each link must
complete new generation rounds or obey its pool target/capacity limit. Only counts
and fixed status text are printed, never keys or message bodies.

This is graceful Docker manager stop/start during active application traffic,
not a deterministic crash at a relay commit boundary. In-flight requests may finish
before shutdown; no particular failure count is required. Separate existing crash
tests cover commit boundaries. The test restores the manager and closes chat workers
on exceptions/Ctrl+C. Running link policies and enabled generation are required;
it does not alter link policies to satisfy the test. No image rebuild or bundle
source refresh is needed. This Docker scenario passed in an operator run: one of
eight active messages completed, seven failed without retries, and subsequent
policy/generation checks and fresh bidirectional delivery passed.

## Sustained load with container resources

Exit interactive clients and keep the relay deployment running. From the repository
root, run a longer workload with optional read-only Docker sampling:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh load --bundle dist/qkdn-chat \
  --persistent-sae --messages 1000 --concurrency 2 --sample-resources \
  --resource-interval 10 --output dist/chat-sustained-1000-c2.json
```

No image rebuild or bundle refresh is required. Expect roughly five minutes at the
previously measured rate; VM load can change that. Every message consumes a fresh
application key. The output path must be new. Optional sampling is off by default.

The report's `resources` section contains time-ordered Docker snapshots and
per-container first/last memory, memory change, observed peak memory/CPU, and peak
PIDs/tasks. Docker's PIDs count can include threads; it is not just Python process
count. CPU can exceed 100% across cores. Memory is Docker's reported value, not a
Python heap measurement. Only the selected Compose project is inspected, including
its persistent SAE workers; unrelated containers are excluded. No keys, payloads,
process command lines or database contents are inspected.

Initial/final resource samples bracket the workload while SAE workers are alive.
Their elapsed clock begins before the initial sample, separately from workload
latency timing. Sampling adds VM/daemon overhead and can miss short spikes. These
results should not be compared as a pure performance benchmark against unmonitored
runs. Memory growth may reflect generation filling key pools or caches, so this
test alone cannot establish a memory leak or long-term stability.

The interval must be 5–300 seconds. Snapshots are capped at 2048, and project
container count at 32. Sampling failures/dropped snapshots are reported separately;
they do not automatically fail message delivery. Inspect these counters before
interpreting resource statistics. Key/grant expiry under sustained use remains a
separate validation task.

## SAE worker death during key delivery

Exit interactive clients first, keep the relay deployment running, and run:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh check-worker-failure --bundle dist/qkdn-chat
```

This starts test-only worker wrappers and SIGKILLs Alice's worker after receiving
a successful allocation response, then Bob's after receiving a successful retrieval
response. Neither response reaches the host chat provider. The test verifies no
plaintext delivery, a broken provider that cannot resend/restart, removed worker
containers, and durable delivered/null-material grant tombstones. It then creates
explicit new client sessions and checks fresh bidirectional delivery after each
case. Keys are never printed or written to the temporary fault marker; only a
public key ID is stored for metadata auditing and removed during cleanup.

No production fault flag, image rebuild or source refresh is needed for this check
after persistent SAE mode is installed. It deliberately loses consumed simulation
keys. In the allocation case the destination may retain a ready grant until expiry;
an unavailable host response does not cause the controller's already-completed
relay to become uncertain. The test does not claim recovery/reissue of those keys.
Docker socket access is required; run with sudo as above. Cleanup is attempted on
test failures, but SIGKILL of the host test itself can still leave containers.

## Persistent SAE mode

Refresh the Docker bundle source snapshots first; no image rebuild is required:

```bash
sudo docker compose -f dist/qkdn-docker/compose.json down
sudo python3 scripts/update_docker_sources.py
sudo docker compose -f dist/qkdn-docker/compose.json up -d --wait --wait-timeout 180
```

Then benchmark the same workload using one long-lived SAE container/Python process
per party instead of launching a new container per request:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh load --bundle dist/qkdn-chat \
  --persistent-sae --messages 20 --concurrency 2 \
  --output dist/chat-persistent-20-c2.json
```

The same `--persistent-sae` flag works for `run`, `check` and `check-outage`.
Exit any other chat clients first. Worker containers are created for the lifetime
of the chat command and normally removed at exit; they are not permanent services.
They retain only their assigned SAE credentials, and Docker logging is disabled
through a temporary Compose override so key responses stay on private stdin/stdout
pipes. Bounded correlated frames serialize requests per SAE. Failure or ambiguous
IPC marks the worker broken; no request is resent and no worker is automatically
restarted. Normal non-200 HTTPS responses may be followed by new independent
requests. Abrupt termination of the host can leave named `qkdn-sae-worker-*`
containers; inspect Docker status before manually removing those test containers.

The worker reuses its Python process and TLS identity context, but opens and verifies
a fresh PQC HTTPS connection for each request, preserving the existing server HTTP
profile. Every message still gets a fresh key. It does not cache application keys.
The Docker CLI pipe is a VM-local adapter, not a new unencrypted remote interface.

`sae_worker_startup` records startup separately, before workload timing begins.
`worker_get_command` / `worker_retrieve_command` measure private IPC round trips
(including HTTPS), and their residuals exclude measured identity/HTTPS phases.
`key_delivery_latency` keeps the same request-send to full-key-response boundaries.
Compare end-to-end latency and throughput with the prior one-shot workload; no
performance improvement is claimed until the Docker run is measured.

## Relay admission and failure diagnostics

After refreshing the running Docker bundle sources, overlapping relay requests
wait up to two seconds for the controller's allocation lock. At most eight requests
can be active/waiting; overflow returns `relay_admission_full`, and a wait timeout
returns `relay_admission_timeout`. These rejections happen before choosing/reserving
keys and starting a durable transaction. There are no retries or FIFO guarantees.
Transactions already started retain the existing uncertain-outcome behavior.

Load reports include `key_service_failure_reasons`, using a fixed allowlist of
public codes from local SAE responses. Examples include `relay_no_paired_route`,
`relay_outcome_uncertain` and `insufficient_local_keys`. Unrecognized/older responses
use a generic code; arbitrary exception text and server messages are never copied
into reports. Receiver-side failures can still appear as transport/protocol errors
when the peer rejects the chat RPC. Waiting does not guarantee all concurrent
requests succeed under resource pressure or long transactions.

## Repeatable load test

The primary `key_delivery_latency` fields (`allocation` and `retrieval`) measure
**complete key response received − key request send start**, inside the SAE.
The timer starts immediately before `sendall` and stops immediately after the full
HTTP response is read. It excludes Docker, identity setup, TCP/TLS establishment,
JSON decoding and connection cleanup. It includes request transmission, network
round trip and KME processing/relay/waiting; it is not network propagation alone.
Only valid successful key responses contribute. Non-200 responses contribute to
`sae_*_request_response` timing, but never to successful key-delivery latency.
`sae_*_connection_setup` separately records TCP/TLS setup and peer verification.
Refresh Docker bundle sources to receive these timings. Older bundles show zero
samples and null latency values rather than substituting whole-command timings.

Load reports now include `phase_latency`, with counts, mean and percentiles for:

- `etsi_get_total` / `etsi_retrieve_total`: key-provider wall time, including failures.
- `docker_get_command` / `docker_retrieve_command`: completed Docker command wall time.
- `sae_get_https` / `sae_retrieve_https`: in-container TCP/TLS/HTTP request time.
- `sae_get_identity` / `sae_retrieve_identity`: in-container TLS identity setup.
- `docker_get_residual` / `docker_retrieve_residual`: Docker wall time minus those
  two measured in-container phases. This includes container startup, Python imports,
  certificate preflight, CLI overhead and scheduling; it is not isolated startup.
- `sender_peer_probe`, `sender_encrypt`, `sender_peer_delivery_and_ack`, and
  `receiver_decrypt`: application stages, recorded when each stage completes.

Phases overlap. Peer delivery includes receiver retrieval, and Docker time includes
SAE HTTPS/identity time. Do not add the phase means. Counts can differ after errors.
The in-container timing fields require refreshing Docker bundle sources; older
bundles continue working but cannot provide HTTPS/residual breakdowns. All elapsed
times use monotonic clocks within their own processes; hosts need no clock sync
for these measurements. No payloads, keys or key IDs are included in timings.

Exit interactive clients first, keep the relay deployment running, and run from
the repository root:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh load --bundle dist/qkdn-chat \
  --messages 20 --concurrency 1 --output dist/chat-load-20.json
```

The output file must be new. It is created with mode 0600 before consuming keys;
existing files are never overwritten. No keys or message text appear in the report.
Synthetic messages alternate Alice/Bob and use fresh keys without retries. Limits
are 1–1000 total messages, 1–8 concurrent sends, and 64–4096 bytes per message.
Optional `--interval 0.2` spaces task submissions; `--message-bytes 1024` changes
payload size. Start with concurrency 1, then compare a new run with concurrency 2.

Reports contain unique receipts, acknowledgments, failed/uncertain sends, duplicate
or unexpected receipts, elapsed time/throughput, and latency percentiles (nearest
rank). Latency includes Docker SAE-container startup, key allocation/retrieval,
TLS and message acknowledgment; it is not bare network latency or QKD generation
rate. Throughput includes configured submission pacing. Receipts are counted at
the end of workload execution; messages that finish later are outside that window.

ETSI counts show attempts and confirmed allocations/retrievals. Confirmed allocation
bits are application key material, not total hop-pool consumption; uncertain requests
can consume additional resources. Received/acknowledged counts may differ if an
acknowledgment is lost. High concurrency can expose existing controller/allocation
serialization limits and return 503. The command reports failures and exits nonzero
without retrying. No Docker rebuild or source refresh is required.

To test a relay-node outage automatically, exit both interactive chat parties first:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh check-outage --bundle dist/qkdn-chat
```

This checks baseline delivery, stops only `qkdn-docker` node B, confirms new key
allocation fails without delivering a message, starts B, checks network readiness,
and exchanges fresh messages in both directions. The failed message is not retried.
Cleanup attempts to restore B on failures/Ctrl+C and closes the chat proxies. Allow
a few minutes; keep the A–B–C deployment running. The direct project is not needed.
No image rebuild or bundle source update is required for this host-side check.

Each message uses a fresh distributed ETSI 014 key for AES-GCM encryption. The
client obtains/retrieves keys through the existing authorized Docker SAE clients,
capturing their output privately. Peer ciphertext and key IDs travel through
per-party HAProxy listeners with pinned mutual PQC TLS. Separate chat transport
credentials are prepared; node/controller credentials are never exported.
The client uses blocking sockets and threads without asyncio or automatic retries.

Ensure the A–B–C Docker deployment is running and has available paired keys.
Bundles are already prepared in `dist/qkdn-chat/{alice,bob}`. From the repository
root, verify two-direction delivery:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh check --bundle dist/qkdn-chat
```

No image rebuild or source refresh is needed. The wrapper loads `.chat-deps` for
the existing cryptography dependency and sets the PQC OpenSSL policy before SSL
imports. The selected Python/OpenSSL environment must support PQC TLS. Docker
access is required for this VM-local SAE adapter; keys stay in process memory and
are never printed by the automated check.

For interactive chat, start one command in each of two terminals:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh run --bundle dist/qkdn-chat/alice
```

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh run --bundle dist/qkdn-chat/bob
```

Start both before sending. Enter text and press Enter; `/quit` exits. The limit
is 4096 UTF-8 bytes. Interactive mode displays plaintext. Durable key-ID tombstones
reject repeated key use across restarts; keep each party's `state/` directory.
Failed/ambiguous operations are not retried and can lose consumed keys/messages.
This is a local demonstration, not exactly-once delivery or a remote-host installer.

Chat proxy/backend ports are 19001/19101 and 19002/19102. Do not run the automatic
check alongside the interactive parties on those ports. Chat certificates last
30 days; keep `authority/` offline. Each party bundle has only its own chat private
key and public trust material.

To prepare a new directory, including for direct delivery:

```bash
QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_chat.sh prepare \
  --compose dist/qkdn-direct/compose.json --output dist/qkdn-direct-chat
```

Preparation refuses overwrite and preserves existing SAE credentials and runtime
state. Only run one chat pair at a time on the default ports.
