# Local live dashboard

Start in the existing environment:

```sh
conda run --no-capture-output -n netSquid python -m qkdn_simulator.dashboard
```

Open **http://127.0.0.1:8765** on this machine. The launcher creates a new, seeded seven-node/five-link demo using both engines. It does not attach to a previously exited example. No extra packages are required.

The simulation runs for 3600 seconds by default; afterward the dashboard retains its final state until Ctrl-C. Use `--duration 120` for a shorter run or `--port 8766` to avoid an occupied port. Closing the browser does not stop the simulation. Ctrl-C in the launching terminal shuts down the server, clients and simulator tasks.

## What the view means

- Select a topology node with a click, Enter or Space to inspect its pool and modules. Solid edges indicate abstract mode; dashed edges indicate protocol mode. Parallel configured links have separate curves.
- Stored candidate counts are actual current pool records, not cumulative acquisitions. Total stored counts include both copies of paired link keys at their respective endpoints. Supply-ready counts exclude unsynchronized BUFFERED records and remain zero in this milestone.
- The inspector shows pool bits/capacity, admission drops, functional-element status, queue occupancy and the last 60 received utilization samples. KSA, network controller and FCAPS operations remain deferred. KMA status is local buffering, not a secure service claim.
- Link telemetry shows delivered batches, aborted batches, last estimated QBER and maximum generation wake-up lateness. The configured protocol rate is a raw-bit rate; abstract mode's setting is an effective secret-bit rate. A batch rejection does not necessarily mean the link is permanently down.
- Pause display stops browser updates only. The simulator continues running. A connection error preserves the last snapshot with a disconnected label; it never invents live values.

The backend samples aggregates every 0.5 seconds; the browser polls every second without overlapping requests and retains 60 samples per node. This is near-real-time observability, not hard real-time timing. Worker failures produce a fault status. The global worker-fault flag does not isolate root cause to a specific node.

## Attach to a custom simulation

`DashboardServer` accepts your existing `SimulationController` instance. Start and close the dashboard in that same asyncio event loop:

```python
from qkdn_simulator.dashboard.server import DashboardServer

# sim = SimulationController(your_config)
dashboard = DashboardServer(sim, port=8765)
await dashboard.start()
try:
    await sim.run(120)
finally:
    await dashboard.close()
```

The provided CLI uses the demo topology; change your own Python configuration when using this API. Live topology edits and remote process discovery are not implemented.

## Scope and boundaries

This is a read-only HTTP observability endpoint, bound only to IPv4 loopback. It is not Ak, Kq, Kx, Qdist or another QKDN reference-point adapter, and does not advance Milestone 3. There is no TLS or login. Do not expose or proxy it onto a public network as a protected service.

Only aggregate counts, configured topology and scalar protocol statistics are serialized. The API never exports key material or key identifiers. Static routes are allowlisted; requests have bounded headers, client count and timeouts; Host/Origin checks restrict local same-origin access. This minimal server is not intended as a general-purpose production HTTP server.

## Optional M3 transport

Launch with `OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" conda run --no-capture-output -n netSquid python -m qkdn_simulator.dashboard --pqc`. The simulation uses disposable ML-DSA certificates and verified hybrid TLS; the dashboard notice reports this mode. Existing fixture-mode processes are not automatically migrated. The viewer itself remains loopback HTTP, not a TLS reference-point endpoint.
