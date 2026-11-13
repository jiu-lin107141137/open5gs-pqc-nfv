# Controlled SAE workloads and independent chat parties

## Start the simulator and panel

From the project root:

```bash
conda activate netSquid
OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" \
  python -m qkdn_simulator.dashboard --key-delivery --duration 3600 \
  --session-dir .chat-sessions/demo1
```

Open http://127.0.0.1:8765. Wait for `Chat bundles ready` in the terminal before starting chat clients. The session directory must be new; choose another name for a later run. The simulator's temporary CA/KME keys remain separate from exported client bundles.

### Local simulated SAEs

Use **Pause all local SAEs** to atomically pause every local workload, including Alice–Bob relay; **Resume all local SAEs** restarts them. Wait for the control confirmation and for all rows to report paused. Any in-flight paired delivery finishes first, then local SAE success and keys-issued totals stay fixed. Rate edits do not change pause state.

Each row of **SAE key delivery and trusted relay** has a target rate in keys/second and Apply and Pause/Resume buttons. The default is 0.5 matching key pairs/second per row; the range is 0.01–20. Rates are offered demand, not guaranteed supply: insufficient resources increase unavailable attempts. A successful pair consumes the relevant source/relay resources and retrieves both SAE copies.

The Alice–Bob simulated relay-request row starts paused. Relay occurs only in response to an SAE `enc_keys` request: an external chat request or requests from this row after explicitly resuming it. Background synchronization and pool-limit changes never initiate relay. Resume-all explicitly enables this simulated requester too.

Rows run independently. A slow request does not cause catch-up bursts. Pause stops new requests for that row; an in-flight operation can finish. Resume restarts scheduling. Lifetime average keys/s is the successful-pair average since workload creation, including paused time. These controls do not pause generation, background key synchronization, or external chat clients. Display pause in the page header only freezes rendering.

Controls travel over a same-origin loopback WebSocket. This is a local simulator UI control, not an additional SAE–KME or element REST API. Key delivery remains ETSI 014; KME messages and chat use protected sockets.

### Request visibility

**SAE key requests** distinguishes `local simulated` and `external chat` identities. It shows KME, operation, attempts, successes, keys issued and last HTTP status. Keys issued means the KME committed a successful response; it cannot prove a remote application received it. The panel never receives chat plaintext, key bytes, ciphertext or key IDs. TLS failures before SAE authentication do not produce a named SAE request row.

## Two chat windows on this machine

The encryption library was installed into `.chat-deps` without modifying netSquid. To reproduce that installation:

```bash
python -m pip install --target .chat-deps --only-binary=:all: 'cryptography==46.0.3'
```

In two separate terminals, from this checkout and with `netSquid` activated:

```bash
# Terminal 2: Alice
bash scripts/run_chat.sh --bundle .chat-sessions/demo1/alice
```

```bash
# Terminal 3: Bob
bash scripts/run_chat.sh --bundle .chat-sessions/demo1/bob
```

Start both windows before sending. Alice listens on TCP 9101; Bob listens on 9102 by default. Use `--listen-port` and the other party's `--peer-port` if those ports are occupied. Messages are displayed as Base64 ciphertext. Hover over a message, or focus it with the keyboard, to reveal its locally decrypted plaintext; leaving/focusing elsewhere returns to ciphertext. The UI retains only the most recent 100 messages and does not save chat history.

Each message obtains a new 256-bit key from the sender's KME via ETSI `enc_keys`. The recipient retrieves the matching key via `dec_keys`. A key is used for one AES-256-GCM message, with a fresh 96-bit nonce and authenticated sender, receiver, message ID and key ID. Authentication/tag failures and repeated key IDs are rejected. Chat sockets additionally authenticate both parties using the existing PQC TLS policy. See the [cryptography AESGCM documentation](https://cryptography.io/en/46.0.3/hazmat/primitives/aead/) for the encryption primitive.

Ciphertext reveal is a display choice, not access control: the local party already possesses the plaintext. No plaintext or key material is printed to logs. The input and in-memory message view are intentionally plaintext on the local desktop.

## Parties on different VMs

The simulator stays on its host. Each VM needs this checkout (or an installed project with the launch configuration), Python 3.10 with an OpenSSL 3.5-capable `ssl` module and the private handshake callback used by this project, an `openssl` CLI supporting ML-DSA-65, the chat dependency above, and Tk with a graphical desktop. The chat parties do not run the quantum simulation. A headless SSH shell alone cannot display the desktop windows.

On the simulator host, expose only the mutually authenticated ETSI listeners:

```bash
OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" \
  python -m qkdn_simulator.dashboard --key-delivery --duration 3600 \
  --session-dir .chat-sessions/vm-demo1 \
  --etsi-bind 0.0.0.0 --public-host SIMULATOR_IP
```

Replace `SIMULATOR_IP` with the reachable IP or DNS name. The exported `client.json` records the KME port selected for that session. Allow the appropriate ports through your existing VM/host network configuration; the launcher does not modify firewalls. Internal KME socket listeners and the dashboard remain loopback-only.

Transfer **only** `vm-demo1/alice` to Alice's VM and **only** `vm-demo1/bob` to Bob's VM using your trusted file-transfer mechanism. Each bundle contains that party's private identity key and public CA/KME/peer certificates. It contains no CA private key, KME private key or other party's private key. Do not give both identity bundles to an untrusted party.

Alice VM:

```bash
bash scripts/run_chat.sh --bundle /path/to/alice \
  --listen-host 0.0.0.0 --listen-port 9101 \
  --peer-host BOB_VM_IP --peer-port 9102
```

Bob VM:

```bash
bash scripts/run_chat.sh --bundle /path/to/bob \
  --listen-host 0.0.0.0 --listen-port 9102 \
  --peer-host ALICE_VM_IP --peer-port 9101
```

Peer chat is direct TCP between the parties. SAE key requests go through the shared HAProxy. You can override `--kme-host` and `--kme-port` if network forwarding changes the exported address. The test certificates use the existing logical `gateway.local` SAN; explicit certificate pins bind actual KME/party identities rather than trusting an IP address alone.

## Failure and verification limits

No automatic retry is performed after an uncertain delivery. A key may be consumed even if the message or acknowledgement is lost. Receiver replay history is bounded at 100,000 key IDs; reaching the bound fails closed. Test certificates last two days, and bundles belong to the running simulator session. Durable recovery, certificate rotation and production secret storage remain unimplemented. Simulated QKD material is research data, not production entropy.

Validation runs Alice and Bob in separate OS processes with real PQC sockets, ETSI requests, shared HAProxy and trusted relay. It checks bidirectional message recovery, ciphertext replay rejection, tamper rejection, restricted bundle contents, and external request counters. Separate tests exercise paced scheduling and pause/resume through the actual control WebSocket. The Tcl runtime is available; GUI hover rendering and an actual cross-VM network were not visually/remotely tested in this environment.

Background synchronization continues while local SAEs are paused. Link pool rows distinguish buffered, ready and reserved keys; stored bits alone do not indicate allocatable capacity. Protected communication lists synchronization worker status and error counts. Restart the simulator after upgrading to enable the new workers; existing chat bundles belong to the old session and must be replaced with newly exported bundles.

## Observe relay rerouting

The topology highlights the **last selected relay path** in amber. The trusted-relay panel shows the node sequence and outcome, including “no feasible route.” It is a record of the latest request, not a promise that this route remains available. Selection prefers fewer hops, then the available bottleneck among candidates examined.

1. Pause all local SAEs, then resume only the **Alice–Bob relay** row. Alternatively leave local SAEs paused and send chat messages.
2. Select a node in the topology. In **Relay resource experiment**, choose one of its links and set the maximum number of 256-bit keys. Zero depletes the link.
3. Click **Reduce / set limit** and check the control confirmation. Both endpoint pools receive the limit; excess buffered/available copies are retired together. Active reservations cause rejection; wait until deliveries finish and retry.
4. For the demo's middle path, deplete **Q04 or Q05**. The next Alice–Bob relay request selects the upper/lower route if it has enough synchronized keys. If none is feasible, the panel reports that rather than displaying an old route as current.
5. **Restore default limit** permits fresh generation again. Deleted keys are never restored. After refill, a later request can return to the shorter middle route.

Limits remain until changed or the simulator restarts. They affect direct SAE supply and external chat as well as relay. They do not change physical pool capacity or the configured generation rate; new arrivals above the limit are rejected. This is a local simulator resource intervention using the existing control WebSocket, not a new ETSI endpoint or a KME-to-KME protocol. Setting an increased limit permits refill; it does not manufacture keys.

## Relay failure notifications

When an outgoing chat key request fails, the chat status shows a sanitized reason: no route with enough synchronized keys, unavailable route discovery, or an uncertain relay outcome. Messages are not automatically retried. An uncertain relay may have consumed/reserved keys even though no message was sent.

The dashboard's **Relay failure log** shows timestamp, requesting/recipient SAEs, requested key count, stage, attempted route and reason. Discovery failures may have no selected path. Each source KME retains its latest 100 failures in memory; restarting clears the log. No key IDs, key bytes, ciphertext, plaintext or raw exception strings are logged. Ordinary direct-link supply failures remain visible in the SAE request counters; they are not labeled relay failures.

Chat errors now appear as persistent red **DELIVERY FAILED** entries (within the 100-entry in-memory history), not only in the status bar. The sender also notifies its connected authenticated peer when its KME rejects the key request. This notice contains a fixed error code, no message plaintext or key material. If the notice cannot be acknowledged, the sender sees that notification delivery could not be confirmed. Both chat applications must be restarted after upgrading; an offline party cannot receive a live failure notice.

## Dashboard navigation

The dashboard uses a topology view and a tabbed detail panel: **Node**, **SAE controls**, **Relay & logs**, **Links**, and **Requests**. Selecting a topology node opens its Node tab. Tabs support left/right arrow keys and Home/End. Each tab keeps its content mounted while live updates continue; control confirmations stay above the panels. Wide, tall desktop windows keep the main workspace within the viewport; smaller windows stack the detail panel below the topology with independent scrolling. Large tables appear as labeled records in the side panel.

Topology has independent **− / + / Reset view** controls (50–400%). Scroll over the graph to zoom around the pointer; drag to pan. Focus the graph for keyboard controls: +/− to zoom, arrow keys to pan, Home or 0 to reset. Camera position is retained across live refreshes and node selection. Browser Ctrl+wheel zoom is left unchanged.

Use **A− / A+ / Reset text** beside the dashboard theme switch to set interface text size from 80% to 140% in 10% steps. The browser remembers the preference; reset restores 100%. Topology labels retain their diagram sizing—use the graph's own zoom controls to enlarge them.

On wide desktop layouts, drag the divider between topology and the tab panel to resize their widths (topology range 30–70%). The browser remembers the split. Focus the divider and use left/right arrows, Shift+arrow for larger steps, or Home/End for the limits. Double-click or press Enter to restore the default split. The divider is hidden when panels stack on smaller screens.

### Convenience launcher for the original seven-node simulator

```bash
conda activate netSquid
bash scripts/run_seven_node_simulation.sh
```

This starts the original asyncio-paced seven-node dashboard at port 8765 with
key delivery enabled and a fresh timestamped chat-bundle directory. Wait for
`Chat bundles ready` and use the printed directory for Alice/Bob's `--bundle`.
It defaults to 3600 seconds. Override with `--duration`, `--port`, or
`--session-dir .chat-sessions/NEW_NAME`. All paths resolve from the repository
root. Ctrl-C shuts down the simulator. This is distinct from
`run_local_simulation.sh`, which launches the distributed three-node example.
