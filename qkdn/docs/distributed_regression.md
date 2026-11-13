# Distributed regression suite

## Startup and actionable preflight

Without `--start-required`, preflight does not start deployments. It identifies the
project and missing services and prints an exact shell-quoted startup command.
It also distinguishes missing/invalid configuration, mismatched chat bundles,
unexpected expiry project names, active one-off containers, duplicate project
names, an existing output directory and another active regression runner.
Docker command failures identify the project and an inspection command without
printing raw daemon stderr.

To explicitly start only deployments selected by the test flags and wait for their
health checks before running:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh --start-required \
  --include-expiry --include-https-expiry --include-relay-expiry \
  --include-controller-restart
```

This selects the main relay project and both expiry projects, but leaves the direct
project alone. The runner validates all selected configurations and the output
path before starting anything. It starts only managers, nodes and dashboard proxies,
never SAE client profiles. Startup uses `--no-build --pull never`: required images
must already exist. Volumes and credentials are preserved; there is no provisioning,
source refresh, volume deletion or automatic test retry. A selected project with
active SAE/fault one-off containers is refused to avoid duplicate state owners.

Explicitly started services are included in the cleanup/startup snapshot and remain
running afterward. A startup failure can leave some selected services running;
inspect the named project's status rather than deleting state. Without this flag,
start selected projects yourself as in the examples below. The new startup mode
has local tests and passed the operator's thirteen-check Docker run saved at
`dist/regression/20261112T131056Z-505e41d3/summary.json`.

Exit interactive chat clients and other fault/load tests first. Keep the existing
A–B–C Docker deployment running with available keys and current bundle sources.
From the repository root:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh
```

The default nine sequential checks cover relay/graceful restart, reservation crash,
relay prepare/forward crashes, lost-acknowledgment/orphan recovery, asymmetric
inventory recovery, persistent chat, chat relay outage, worker failure, and a
20-message persistent chat load at concurrency 2. They deliberately stop/restart
test entities and consume/quarantine simulation keys. No key state is reset and no
volumes are deleted. Allow roughly 10–20 minutes; bounded inventory scans or slower
hosts can take longer. Each step has a default 900-second deadline.

Progress names and elapsed-time updates appear on the terminal. On first failure
or timeout the remaining steps are not run. Child stdout is discarded and stderr
is drained without retaining raw text; only explicitly allowlisted `DIAGNOSTIC:`
codes are saved in the step's `diagnostic` field and shown on failure. Some child
checks still provide only an exit status. Reports contain metadata only. A new private directory under
`dist/regression/<UTC timestamp>-<unique suffix>/` contains:

- `summary.json`: overall result, each step's status/exit code/duration and cleanup.
- `load.json`: workload counts, latency, throughput, key-request and phase statistics
  if the load step completed. No keys, key IDs or message bodies are retained.

The summary is updated atomically after every step and during final cleanup. A
nonzero command exit means failure, interruption or incomplete cleanup. Startup
preflight errors occur before the report directory is created. A workspace lease
prevents two copies of this runner operating concurrently; it does not block
independent chat/fault commands, so do not run them alongside it.

Use `--messages 100` for a longer final load test, `--step-timeout 1800` for slower
hosts, or `--output dist/regression-my-run` to choose a new output directory. Existing
directories are never overwritten. Custom `--compose` and `--bundle` must refer to
the same prepared A–B–C deployment.

Add `--include-expiry` to append an isolated production-KM expiry check in a
temporary database inside the Ubuntu image (ten checks instead of nine). It does
not modify live pools or claim end-to-end HTTPS expiry coverage. This can be
combined with `--include-direct` for eleven checks.

Add `--include-https-expiry` to include the verified end-to-end SAE expiry test.
The dedicated `qkdn-expiry` project must already be running; the runner preflights
it and includes it in cleanup. Other expiry projects are rejected. Example:

```bash
sudo docker compose -f dist/qkdn-expiry/compose.json up -d --wait --wait-timeout 180
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh --include-expiry --include-https-expiry
```

This runs eleven checks: nine defaults, isolated KM expiry and actual SAE HTTPS
expiry. Add `--include-direct` for twelve after starting the direct project too.
The eleven-check combination passed in the operator run saved at
`dist/regression/20261112T110514Z-b60509e5/summary.json`. The twelve-check combination
including direct recovery remains unverified as a combined run.
`--expiry-compose PATH` can select a prepared location,
but its Compose project must still be named `qkdn-expiry`. The short-TTL test pauses
and resumes only that project's generation; live relay/direct pools are untouched.

## Include relay expiry

Add `--include-relay-expiry` to append the separately verified delayed-hop expiry
scenario. Its dedicated project must already be running and is included in cleanup:

```bash
sudo docker compose -f dist/qkdn-expiry/compose.json up -d --wait --wait-timeout 180
sudo docker compose -f dist/qkdn-relay-expiry/compose.json up -d --wait --wait-timeout 180
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh \
  --include-expiry --include-https-expiry --include-relay-expiry
```

This runs twelve checks without the direct recovery project or controller-restart
option; the default remains nine. The twelve-check combination
passed in the operator run saved at
`dist/regression/20261112T113808Z-31b20943/summary.json`; the thirteen-check combination
with direct recovery is still unverified. `--relay-expiry-compose PATH` selects a prepared
location whose project must remain named `qkdn-relay-expiry`. No image rebuild or
bundle source refresh is required for this runner update.

## Include controller restart

Add `--include-controller-restart` to append the separately verified active-chat
manager stop/start test. It needs only the main A–B–C project and existing chat
bundles, not another deployment. It counts active acknowledgments/receipts,
checks offline allocation rejection, restores the manager and dashboard, verifies
unchanged node boots and durable link policies, then checks generation and fresh
delivery. No failed message is retried.

Adding it to the verified twelve-check configuration makes thirteen checks. The thirteen-check
combination passed in the operator run saved at
`dist/regression/20261112T121320Z-87ae1fc5/summary.json`.
Example (both expiry projects must already be running, or add `--start-required`):

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh --include-expiry --include-https-expiry \
  --include-relay-expiry --include-controller-restart
```

## Include dynamic channel updates

Add `--include-channel-update` to append the separately verified live AB loss/noise
test. It uses the main project and chat bundles, requires a healthy running AB
baseline, saves the original policy metadata, and restores it on normal completion
or failure. It verifies endpoint versions, observed channel effects, absence of
KMA records for aborted rounds, and generation/fresh chat after restoration.

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh --start-required \
  --include-expiry --include-https-expiry --include-relay-expiry \
  --include-controller-restart --include-channel-update
```

This selects fourteen checks; the direct project stays unselected. The combined
fourteen-check run is pending. Including configuration recovery below gives fifteen;
every optional flag including direct recovery gives sixteen. The runner option needs no rebuild or source refresh once the
standalone channel test has passed with current node telemetry.

## Include interrupted configuration recovery

Add `--include-config-recovery` for the separately verified post-activation RPC
interruption and B restart scenario. It checks durable pending gates, no new QKD
sessions while blocked, reconciliation of the same proposal/version, original-policy
restoration, and fresh generation/relay. It needs only the main project and its
existing credentials/state. Example fifteen-check selection, without direct:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh --start-required \
  --include-expiry --include-https-expiry --include-relay-expiry \
  --include-controller-restart --include-channel-update --include-config-recovery
```

The combined fifteen-check run is pending. No rebuild or source refresh is needed
after the standalone channel and configuration tests have passed.

## Include direct delivery

The direct project is opt-in and must already be running:

```bash
sudo docker compose -f dist/qkdn-direct/compose.json up -d --wait --wait-timeout 180
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh --include-direct
```

This adds the direct SAE prepare/commit acknowledgment recovery check. The runner
does not start an otherwise stopped project unless `--start-required` is explicitly
selected, and does not install dependencies.
No image rebuild is needed for this host-side runner.

## Failures and cleanup

On Ctrl+C or timeout the runner first sends SIGINT so child test finally blocks
can clean up, then force-stops the child process group after 30 seconds if needed.
Cleanup requests startup of services that were initially running and recreates a
dashboard proxy to reattach its manager network namespace. The recorded
`restored_start_requested` means Docker accepted startup, not that all services
passed another health check. Inspect `sudo docker compose -f dist/qkdn-docker/compose.json ps`
after failures. If a state-owning one-off container remains, cleanup refuses to
start duplicate normal services and records a manual-check status. It does not
remove unrelated containers or automatically retry a failed test.

Use the failed step name to run its original standalone test and see diagnostics.
An automatic orphan-retirement timeout now emits `orphan_retirement_timeout`.
Relay-forwarding expiry reports `relay_expiry_inventory_timeout`,
`relay_expiry_marker_missing`, `relay_expiry_hop_not_rejected`,
`relay_expiry_unexpected_grant` or `relay_expiry_key_audit_failed` for the relevant
stage. Its isolated 12-second pools are refreshed through normal pause/expiry/
resume and diagnostic rounds so independent AB/BC cycles cannot silently strand
the readiness check. This host-side test update needs no image rebuild or source
refresh. Retest the standalone scenario before rerunning a failed full suite.
Inventory failures additionally distinguish `inventory_control_changed`,
`inventory_target_changed`, `inventory_no_suitable_keys` and
`inventory_recovery_timeout`. The inventory scenario selects the newest mature
paired keys instead of the oldest keys near expiry. Production reconciliation
checks recent peer quarantine events before its bounded full inventory pages,
so new mismatches can be handled without waiting behind large available pools.
This fast path preserves the local key-age grace and never revives uncertain
keys; full scans remain necessary for older mismatches outside the recent window.
Refresh all manager/node bundle sources before retesting this change.
After large load tests, refresh all relay bundle sources to include pending-only
relay recovery scheduling; older versions page through completed journals and
can delay orphan retirement beyond the test deadline. The corrected worker saves
completion markers only after all route nodes acknowledge; offline peers stay
pending and no failed key-consuming test is automatically retried.
The orphan test accepts either quarantine or natural expiry, with cleared material,
but additionally requires the controller's durable all-node retirement acknowledgment
marker. A grant can expire before the recovery grace period ends; expiry alone is
not proof that recovery ran. On timeout, the standalone check prints the grant's
sanitized lifecycle state and whether the marker exists.
## Eight-node topology

Add `--include-mesh` to include the independently verified eight-node routing
scenario. `--mesh-compose` defaults to `dist/qkdn-mesh8/compose.json` and must
identify the isolated `qkdn-mesh8` project. Preflight validates this selection
before starting any project; `--start-required` also starts/waits for its manager,
eight nodes and dashboard. The report includes this deployment, the
`eight_node_alternate_route` step, and cleanup results.

The previously verified fifteen-check selection plus mesh gives sixteen checks:

```bash
sudo env QKDN_PYTHON="$HOME/anaconda3/envs/netSquid/bin/python" \
  bash scripts/run_distributed_regression.sh --start-required \
  --include-expiry --include-https-expiry --include-relay-expiry \
  --include-controller-restart --include-channel-update \
  --include-config-recovery --include-mesh
```

The first combined sixteen-check run stopped at inventory recovery
(`20261112T151547Z-d086ebb6`), before the mesh step. Recovery now propagates
recent exact-ID peer quarantines even when a generation round holds the link
lock, preventing this path from being starved by repeated busy sweeps. The
node still enforces the age grace and available-only transition; full inventory
scans remain under the round lock. Refresh the main deployment's sources and
retest inventory recovery before the combined run. The operator's subsequent
standalone Docker inventory-recovery run passed, including healthy-control
preservation and fresh relay delivery. The combined sixteen-check rerun then
passed, including startup of all four selected projects and the eight-node
alternate-route step. Operator-reported summary:
`dist/regression/20261112T153602Z-efa91668/summary.json`.

Tests run
sequentially; selected projects remain running afterward with state preserved.

Key-consuming tests must be rerun explicitly. Repeated Ctrl+C or killing the runner
itself can prevent cleanup; inspect named test/worker containers before restarting
normal entities against the same state volume.
