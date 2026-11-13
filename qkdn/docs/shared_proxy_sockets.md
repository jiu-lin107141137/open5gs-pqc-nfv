# Shared-proxy socket transport

The simulator now supports one socket service per node behind one local HAProxy process:

```text
Node A socket client -> shared HAProxy -> Node B socket listener
                           |
                  other node listeners
```

This implements element-to-element framed TCP messaging, not an HTTP control API. ETSI GS QKD 014 remains the intended HTTPS interface between SAE and KME; that interface and synchronized key supply are not implemented by this change.

## Run locally

From the project root:

```bash
conda activate netSquid
OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" \
  python -m qkdn_simulator.experiments.shared_proxy
```

The experiment generates temporary ML-DSA-65 identities, starts two node listeners and one foreground HAProxy process on ephemeral loopback ports, runs protocol-mode QKD traffic, checks routing/reconnect/rejection behavior, and stops its processes. It does not start or restart the system HAProxy service. No Docker is required.

For a simulation, pass `SharedProxyRuntime(pki_directory)` from `qkdn_simulator.communication.protocols.proxy_runtime` as the controller's transport. The PKI manifest must contain `node:<ID>` for every configured node, using the existing test-PKI format. The original `TCPRuntime` remains available for existing experiments.

## Protection and routing

HAProxy operates in TCP passthrough mode. It receives encrypted TLS records and never receives private keys or decrypts messages. Each destination has a distinct frontend port on the same proxy process, mapped to that node's listener. This is one shared proxy, not one proxy per node. Routes are generated at startup, not dynamically updated.

TLS terminates at the node listeners. The existing transport verifies TLS 1.3, X25519MLKEM768, mutual ML-DSA-65 signatures, certificate chains and pinned peer identities. Clients pin the intended destination node, and listeners reject frames whose destination differs from their own node. The test PKI retains the common `gateway.local` SAN; distinct node identity is enforced by certificate pinning. Nodes remain in one Python process/event loop; this is network separation, not process isolation or a multi-host deployment.

Qsync/Qdist and local Kq-1 acquisition use the socket path. Existing Kq-2/Kx-1/Kx-2 status probes retain their documented limitations; this change does not implement their deferred procedures. The dispatcher still models logical module ingress within the destination node.

QKD-generated material remains buffered and unsynchronized. No QKD-derived encryption is claimed. The initial transport uses PQC TLS; synchronized allocation, consumption, exhaustion policy, and ETSI 014 key delivery remain subsequent work. HAProxy passthrough does not itself require oqs-provider; the native netSquid OpenSSL endpoints implement the negotiated algorithms.

## Validation

`tests/test_transport.py::test_shared_proxy_integration` runs the real proxy and checks protocol traffic, destination rejection, wrong certificate rejection, reconnection, negotiated algorithms and process cleanup. The experiment emits public handshake metadata and aggregate metrics only. The existing native TLS negative tests remain in the suite.

## Key-supply stage update

The subsequent opt-in `KeyDeliveryRuntime` now provides direct-link synchronized allocation and SAE-facing ETSI 014 HTTPS delivery through this same proxy. See [key delivery](key_delivery.md) for operation, tests, and failure/recovery limits. The base `SharedProxyRuntime` described above intentionally retains its earlier buffered-key behavior.

The dashboard now supports a continuous seven-node key-delivery mode. Run `python -m qkdn_simulator.dashboard --key-delivery` with the simulator OpenSSL configuration; see [continuous dashboard instructions](key_delivery.md#continuous-seven-node-dashboard). The original `--pqc` flag still selects the older native transport without key supply.

KMA storage is now separated by QKD link: one independent pool per attached link, with per-link capacity and dashboard telemetry. See [per-link pool semantics](key_delivery.md#separate-pools-for-each-qkd-link).


## Dashboard topology

```text
          Relay-1 ─── Relay-2
         /                   \
Alice ─────── Relay-3 ───────── Bob
         \                   /
          Relay-4 ─── Relay-5
```

The dashboard uses this seven-node, eight-link layout. Alice and Bob each have three independent link pools; each intermediate node has two. SAE workload requests remain per directly connected pair, not end-to-end Alice–Bob relay. Restart the dashboard process to load the topology.

## Trusted-relay update

Alice–Bob end-to-end key delivery is now implemented via trusted intermediate KMEs. The dashboard runs this workload alongside direct-link delivery and displays the chosen route and consumed local blocks. See [trusted-node relay](trusted_relay.md) for resource costs, validation and failure semantics; this supersedes the earlier statement that relay was unavailable.

## SAE controls and external parties

The panel now controls each local SAE workload's target keys/second and pause/resume state. Independent chat parties can run locally or on other VMs, requesting keys through ETSI 014 and exchanging AES-GCM-protected messages over mutually authenticated PQC sockets. See [launch and deployment instructions](sae_chat.md). Only explicit `--etsi-bind 0.0.0.0` exposes ETSI ports; internal element listeners stay on loopback.

### Independent acquisition channels

Each local node/link module now uses a dedicated persistent authenticated TLS RPC session for Kq-1 acquisition. Node control and classical exchange retain their separate clients. A slow acquire on one link no longer holds the client lock used by other links at that node. Every session preserves ordered requests and its own replay/uncertain-outcome handling, and all sessions close with the runtime.

This adds one connection per link endpoint. The runtime still uses a single asyncio event loop, and node-local store operations still use their existing lock. CPU-heavy processing and growing-history scans can therefore still delay multiple tasks; this change specifically removes acquisition head-of-line blocking at the shared RPC client.
