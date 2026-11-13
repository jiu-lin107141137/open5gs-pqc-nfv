# Multi-server deployment

For separate containers on one VM, see [Docker distributed testing](docker/README.md).

The tooling creates self-contained manager, node, and SAE directories and archives.
Every bundle has its own private key, public trust material, Python source, global
configuration, and run/check scripts. Databases and CA private keys are never
included. The operator's `authority/` directory remains on the provisioning machine.

## Prepare with the current settings

From the repository root:

```bash
conda activate netSquid
export OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf"
python -m distributed_qkdn.deployment prepare \
  --config distributed_qkdn/config/relay_example.json \
  --output dist/qkdn-multiserver --days 30
```

The output directory must not exist. Preparation preserves the configured topology,
addresses, ports, generation targets, and channel parameters. It creates a separate
CA and deployment credentials; the existing localhost PKI/state are not overwritten.
The lifetime defaults to 30 days and is configurable from 1 to 365 days. Provisioning
requires the environment's OpenSSL executable to support ML-DSA-65.

```text
qkdn-multiserver/
├── authority/                  # OFFLINE: CA key and issuer-side credentials
├── bundles/
│   ├── manager-controller/     # Controller private key only
│   ├── node-A/                 # A private key only
│   ├── node-B/
│   ├── node-C/
│   ├── sae-SAE-A/
│   └── sae-SAE-C/
├── manager-controller.tar.gz
├── node-A.tar.gz
├── node-B.tar.gz
├── node-C.tar.gz
├── sae-SAE-A.tar.gz
├── sae-SAE-C.tar.gz
└── manifest.json               # Role/archive locations; loopback endpoint list
```

Copy each archive only to its intended host and extract it as the account that
will run the service. Archives contain private keys and use mode 0600. Do not copy
`authority/` to manager/node/SAE hosts. Public peer certificates are included because
the services pin certificate identities as well as checking the CA and TLS policy.
No runtime package installation or repository checkout is needed inside the bundle.

## Address configuration before real server deployment

The current supplied topology advertises **127.0.0.1 for all four deployments**.
Bundles prepared unchanged are useful for isolated-directory localhost validation;
they cannot communicate across separate machines. `manifest.json` explicitly lists
those loopback endpoints. No server IP addresses are guessed by the tooling.

For actual servers, make a copy of the operator topology and set these fields for
the controller and each node **before preparing bundles**:

| Field | Meaning |
| --- | --- |
| `host` | Routable IPv4 address or resolvable DNS name used by peers |
| `bind` | Local HAProxy listener address, commonly `0.0.0.0` on that server |
| `server_name` | Certificate name verified by peers, e.g. `node-a.qkdn.internal` |
| `server` | Optional physical-host identifier for port validation |
| `port` | Public node/controller PQC RPC port |
| `backend_port` | Private loopback RPC port on that host |
| `etsi_port` | Public SAE HTTPS port on node hosts |
| `etsi_backend_port` | Private loopback HTTPS port on node hosts |

Each generated server certificate includes its configured `server_name` and `host`
in subject alternative names. The socket connects to `host` and validates
`server_name`; they need not be identical. If addresses/names change later, prepare
a new deployment deliberately, rather than silently changing pinned certificates.

Port collisions are checked per declared physical server. If `server` is omitted,
`host` identifies the server. Deployments on distinct servers may use the same
frontend and backend ports. Co-located deployments must use distinct listening
ports; give aliases for the same physical host the same `server` value. The
localhost all-in-one helper still rejects non-loopback deployments.

Allow inbound controller RPC from node hosts; allow node RPC from the controller
and configured peer nodes; allow node ETSI ports from authorized SAE hosts. Backend
ports remain bound to 127.0.0.1 and should not be exposed. The dashboard stays
loopback-only on the controller host. All remote node/controller/SAE connections
still enter the destination HAProxy and terminate mutual PQC TLS at the backend.
No plaintext remote fallback or shared cross-server filesystem is introduced.

## Start a deployment on its host

Each host needs Python 3.10 linked against OpenSSL 3.5 or newer, an ML-DSA-capable
OpenSSL executable on PATH, and HAProxy for manager/node roles. Activate that host's
prepared environment first:

```bash
conda activate netSquid
cd ~/node-A                     # Use the extracted bundle's actual path.
bash check.sh
bash run.sh
```

`run.sh` activates the bundled TLS policy before Python imports SSL, adds only the
bundle's source to its import path, checks certificates/prerequisites, and starts
only the assigned role. Its default database/control state is `state/` inside that
bundle. Reuse this directory across restarts. `QKDN_STATE_DIR` can select another
local persistent path, and `QKDN_PYTHON` can select an absolute Python executable.
The bundle configuration restricts identity loading to its assigned principal.

Start manager, A, B, and C independently, in any order. Generation workers wait
and retry when peers are unavailable. Once all deployments are listening:

```bash
bash check.sh --network
```

The network check verifies negotiated PQC policy and peer identities through
HAProxy. Manager bundles probe controller/node status. Node bundles probe their
manager and adjacent nodes. SAE bundles request authorized ETSI status without
consuming keys. A certificate or peer failure exits with an error; the tool never
retries a key-consuming operation.

## Manager administration and SAE delivery

In the manager bundle:

```bash
bash admin.sh status
bash admin.sh control-link --link-id BC --action configure \
  --parameters '{"loss_probability":0.1,"noise_probability":0.02}'
```

The manager has no node private keys, so it cannot run a probe by impersonating a
node. Use each node's own `check.sh --network` to test node-to-node connectivity.

On the SAE-A host:

```bash
bash run.sh status --peer-sae SAE-C
bash run.sh get --peer-sae SAE-C --output master-key.json
```

Pass only the returned `key_ID` to SAE-C, then on the SAE-C host:

```bash
bash run.sh retrieve --peer-sae SAE-A --key-id KEY_ID_FROM_MASTER --output slave-key.json
```

Output paths must be new. Only the SAE identity's private key is present in its
bundle; clients never require manager or node private keys. Relay remains on demand
and requires sufficient paired keys at every hop. The manager dashboard remains
local to its server: http://127.0.0.1:8767 for the supplied relay topology.

## Optional systemd user services

On the host, after choosing its final bundle location and activating its environment:

```bash
bash service.sh --output qkdn-node-A.service
mkdir -p ~/.config/systemd/user
cp qkdn-node-A.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now qkdn-node-A.service
journalctl --user -u qkdn-node-A.service -f
```

Choose a corresponding unit filename for the manager/B/C. Unit generation does not
install or enable anything automatically. Units pin the current Python executable
and put its environment's `bin` first on PATH so external OpenSSL matches the
selected Python environment. They use a restrictive umask, restart on failure, and
stop the process group, including HAProxy and quantum workers. Generate the unit
again if the bundle moves or its Python environment changes. User services require
an active user systemd manager; boot-time operation after logout additionally
requires the host administrator to enable lingering for that account.

Do not run a manual instance and a service for the same bundle simultaneously.
Node databases already enforce exclusive ownership. Runtime restart/crash rules
remain conservative: pending key transactions become uncertain and used pads never
return to availability.

## Validation and remaining external work

Automated checks cover server-scoped port validation, certificate SAN validation,
exactly one private key per bundle/archive, absence of the CA key, assigned identity
restrictions, and native systemd unit validation. Integration starts generated code
from isolated directories outside the repository, starts nodes before the manager,
checks PQC connections, generates link keys, performs A–B–C SAE relay, and restarts a
node with its own persistent state.

Those checks use independent processes/credentials/directories on localhost. Actual
separate-host routing, firewall configuration, machine clock synchronization, host
performance and WAN latency still require the real servers and routable addresses.
The tooling does not perform SSH login, install environments, alter firewalls, or
renew certificates automatically. Keep clocks synchronized for key/grant expiry.
Long-latency paths remain subject to the simulator's existing RPC/round deadlines.
