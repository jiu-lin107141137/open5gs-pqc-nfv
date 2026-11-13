# Eight-node Docker topology

The isolated `qkdn-mesh8` project has eight node containers, one manager and one
dashboard proxy. Each node has its own HAProxy and persistent state. It uses
Ubuntu 24.04 and the existing authenticated PQC TLS transport.

```mermaid
graph LR
  A --- B
  B --- D
  D --- F
  F --- H
  A --- C
  C --- E
  E --- G
  G --- H
  B --- E
  C --- D
  D --- G
  E --- F
```

SAE-A connects at A and SAE-H at H. Preferred delivery follows A–B–D–F–H;
when B is offline, new allocations follow A–C–E–G–H. Existing uncertain
transactions are not retried or moved to another route.

From the repository root, start the prepared deployment and run its standalone
test:

```bash
sudo docker compose -f dist/qkdn-mesh8/compose.json up -d --wait --wait-timeout 180
sudo python3 scripts/test_docker_mesh.py
```

The test verifies matching end-to-end keys, exact hop-key consumption, cleared
consumed material, endpoint-only grants and rejection of repeated retrieval.
It stops B, checks alternate routing, restores B and checks preferred routing.
It does not print keys. The operator's Docker run passed on 12 November 2026:
all eight nodes passed authenticated PQC TLS checks, all twelve links supplied
paired keys, both routes passed the delivery checks, and the preferred route
recovered after B restarted. It is included in the verified sixteen-check
regression baseline via `--include-mesh`; the operator's combined run passed at
`dist/regression/20261112T153602Z-efa91668/summary.json`. See
[regression instructions](distributed_regression.md#eight-node-topology).

The dashboard is at http://127.0.0.1:18772 on the VM. Existing deployments remain
unchanged. Stop unused test projects to free VM resources before running this
ten-container deployment.

Each link retains its 20 MB storage capacity per endpoint. To limit background
generation on one VM, this example targets 65,536 available bits per link and
resumes below 32,768 bits, with a 0.5-second round interval. These are generation
watermarks, not storage capacity limits. Loss and noise remain configurable per
link.

Stop this deployment without deleting its state:

```bash
sudo docker compose -f dist/qkdn-mesh8/compose.json stop
```

## Concurrent key requests

### Staged stress test

After refreshing every mesh role to the split/combine implementation, run:

```bash
sudo docker compose -f dist/qkdn-mesh8/compose.json down
sudo python3 scripts/update_docker_sources.py --deployment dist/qkdn-mesh8
sudo docker compose -f dist/qkdn-mesh8/compose.json up -d --wait --wait-timeout 180
sudo env PYTHONPATH="$PWD/.chat-deps:$PWD" "$HOME/anaconda3/envs/netSquid/bin/python" \
  scripts/stress_docker_mesh.py --output dist/mesh-stress-01
```

Defaults are 500 allocations at concurrency 4, 1,000 at 8, then 2,000 at 16,
all with zero submission interval and 256-bit application keys. Each successful
allocation is followed by retrieval. The same prefill floor (128 full paired
blocks/link, at least 60 seconds lifetime) applies before each stage, with a
900-second timeout. This floor does not cover all requests; this intentionally
exercises overload and depletion. Failed requests are not retried. The runner
does not change generation rates or targets. Compare actual starting inventories
in stage reports; they need not be identical.

The output directory must be new. It contains a metadata-only `summary.json`
and separate stage reports. Expected allocation failures are recorded and later
stages still run, yielding `completed_with_failures` and exit code 1. Prefill
timeout, interruption or execution error stops subsequent stages. Normal cleanup
closes all SAE workers and leaves mesh services running. Concurrency 16 creates
32 temporary SAE workers in addition to the ten normal mesh containers.

The runner shares the regression lock; close interactive clients and other
standalone workloads first. It does not stop unrelated Docker projects.
Customize stages with matching lists, for example
`--requests 700 700 --concurrency 4 8`. Docker stress verification is pending;
local orchestration tests cover continuation after workload failures and stopping
after prefill timeout. No rebuild or volume deletion is needed.

The load script now waits for at least 128 matching eligible key IDs on every
link by default, after starting its SAE workers and before measuring requests.
It requires at least 60 seconds of remaining lifetime and checks overlap in a
bounded first-512 view as well. Configure these with `--prefill-blocks`,
`--minimum-lifetime`, and `--prefill-timeout` (default 600 seconds). A timeout
saves `status: prefill_timeout` and the last snapshot, sends no allocation
requests, and returns a failure exit code. This is readiness polling, not a
retry of a key-consuming request. A 128-block prefill does not guarantee enough
keys for the whole workload; it establishes a repeatable minimum starting floor.

Reports include `inventory_before`, `inventory_after`, and up to three
`failure_inventory_samples`. Each link includes endpoint eligible counts,
matching-ID counts, a bounded RPC-window overlap count, and an explicit
`endpoint_metadata_unavailable` status if its read-only container query fails.
Key IDs stay in memory and are never saved. Matching scans are capped at 8,192
full 256-bit blocks; fragment bits are included separately in
`tx_total_eligible_bits` and `rx_total_eligible_bits`. Prefill still counts matching
full blocks rather than assuming arbitrary fragment counts represent full blocks.
These aggregate bit fields do not prove fragment pairing. Matching scans are capped at 8,192
eligible IDs per endpoint, with truncation flagged. Snapshots are not atomic:
ongoing generation, expiry and allocations may change the pool between reads.
The lifetime filter is deliberately conservative and can differ from the live
controller's selection window. These are diagnostic observations, not a definitive
classification of any earlier failed allocation. Failure samples run in one
background worker and add some monitoring overhead to the measured workload.

For a comparable pair of runs, use the same prefill/lifetime settings, request
count and interval, run one workload at a time, and inspect actual starting
counts in both reports. Prefill checks a minimum; exact starting counts can differ.
No image rebuild or bundle source refresh is needed for this host-side update.

`scripts/load_docker_mesh.py` sends allocations from SAE-A to SAE-H and retrieves
each successful allocation at H, checking matching key bytes without printing
them. It starts one independent persistent SAE worker pair per concurrency lane
before timing, and closes those workers afterward. No allocation or retrieval is
automatically retried, including failed or uncertain responses.

Start with 1,000 allocations and four concurrent delivery pairs, without an
intentional submission interval:

```bash
sudo env PYTHONPATH="$PWD/.chat-deps:$PWD" "$HOME/anaconda3/envs/netSquid/bin/python" \
  scripts/load_docker_mesh.py --requests 1000 --concurrency 4 --interval 0 \
  --prefill-blocks 128 --prefill-timeout 600 \
  --output dist/mesh-load-1000-c4-inventory.json
```

Then increase to 2,000 allocations and eight concurrent pairs, using a new output:

```bash
sudo env PYTHONPATH="$PWD/.chat-deps:$PWD" "$HOME/anaconda3/envs/netSquid/bin/python" \
  scripts/load_docker_mesh.py --requests 2000 --concurrency 8 --interval 0 \
  --prefill-blocks 128 --prefill-timeout 600 \
  --output dist/mesh-load-2000-c8-inventory.json
```

Each successful allocation causes one retrieval, so 1,000 successful pairs mean
2,000 HTTPS requests. Limits are 10,000 allocations and 16 concurrent pairs.
`--interval` controls minimum scheduled spacing between allocation submissions;
zero is the minimum and means no intentional pacing. It does not set network
latency. Actual throughput is limited by controller admission, key supply and VM
resources. Higher concurrency may produce legitimate admission or pool failures.
Do not run this workload concurrently with regression or fault tests.

Reports include matched delivery throughput, failure reasons, successful allocation
and retrieval key latency (request sent to complete response received), and pair
wall latency including transport setup. Docker startup is excluded. The controller
chooses eligible routes normally; this workload does not stop B or claim a fixed
route. Output files contain metadata only and must not already exist. Local
workload tests pass. The operator's first Docker load run (1,000 allocations,
concurrency 4, zero interval) completed in 136.317 seconds with 374 matched
deliveries and 626 `relay_no_paired_route` failures. Matched throughput was
2.744 deliveries/s. Successful allocation latency averaged 867.87 ms (p95
1,225.28 ms); retrieval averaged 5.76 ms (p95 10.06 ms). All of the first 300
attempts matched; failures accumulated afterward.

This is consistent with available paired inventory becoming the limiting resource:
each source link targets only 256 blocks and each allocation consumes two blocks
on its first link. The two links leaving A therefore buffer at most 256 outgoing
allocations in total at their targets, supplemented by generation during the run.
The 20 MB capacity is a ceiling, not the amount prefilled. The error also covers
unavailable endpoints or unusable paired metadata; the aggregate report alone
does not prove depletion. Compare dashboard link inventory and generation state
during a repeat before attributing every failure to supply. Increasing concurrency
alone cannot increase the rate of new QKD key generation.

To generate a fresh deployment in a new directory, use the mesh configuration
with the deployment builder; the prepared directory must not be overwritten:

```bash
sudo env PATH="$HOME/anaconda3/envs/netSquid/bin:$PATH" python -m distributed_qkdn.deployment.docker_setup --config distributed_qkdn/config/mesh8_example.json --output dist/qkdn-mesh8-new --project qkdn-mesh8-new --dashboard-port 18773
```
