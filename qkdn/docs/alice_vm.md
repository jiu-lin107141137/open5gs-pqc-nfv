# Alice on an Ubuntu VM; Bob and simulator on the original host

The simulator and Bob stay on the original host. Alice runs as an independent desktop application on Ubuntu. Chat traffic is direct mutually authenticated TCP between the VMs; Alice's ETSI 014 key requests go to the simulator's shared HAProxy.

## Network and runtime preparation

Use a common reachable VM network (for example, the same bridged or host-only network). Merely sharing a hypervisor does not establish connectivity. On each VM, inspect `hostname -I` and `ip -br addr` and select the addresses on that common network:

- `SIM_IP`: simulator/Bob host address.
- `ALICE_IP`: Alice VM address.
- `ALICE_USER`: Alice VM's SSH account, if transferring with SCP.

Alice requires a graphical Ubuntu session (or working X forwarding), Python 3.10 with an OpenSSL 3.5-capable ssl module, Tk, the `cryptography` package and an OpenSSL CLI supporting ML-DSA-65. She does not need HAProxy, the simulator's conda environment, liboqs builds or the oqs-provider source. This chat path uses native OpenSSL algorithms. The source package contains the Python modules needed for imports; it does not run quantum generation on Alice's VM.

If conda is installed on Alice, a dedicated environment can be created as follows (package resolution and installation must be checked on that VM):

```bash
conda create -n qkdn-chat -c conda-forge python=3.10 'openssl>=3.5,<3.6' tk pip
conda activate qkdn-chat
python -m pip install 'cryptography==46.0.3'
python -c 'import ssl, tkinter; from cryptography.hazmat.primitives.ciphers.aead import AESGCM; c=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); c.set_ecdh_curve("X25519MLKEM768"); assert hasattr(c,"_msg_callback"); print(ssl.OPENSSL_VERSION); print("Python chat prerequisites available")'
openssl list -signature-algorithms
```

The final command must list ML-DSA-65. Importing Tk does not verify display access; start the application from the Ubuntu desktop terminal. A real chat connection verifies the full TLS policy.

## 1. Start a fresh simulator session on the original host

From the simulator checkout, replace `SIM_IP` with its actual reachable address:

```bash
conda activate netSquid
OPENSSL_CONF="$PWD/qkdn_simulator/gateway/openssl.cnf" \
python -m qkdn_simulator.dashboard --key-delivery --duration 3600 \
  --session-dir .chat-sessions/vm1 \
  --etsi-bind 0.0.0.0 --public-host SIM_IP
```

Use a new session directory if `vm1` exists. Wait for **Chat bundles ready**. Do not use an older demo bundle: certificates, pins and ports belong to their original session. The dashboard remains at http://127.0.0.1:8765 on this host.

## 2. Transfer source and Alice's bundle

In another terminal on the original host:

```bash
python scripts/package_chat.py
scp dist/qkdn-chat-source.tar.gz ALICE_USER@ALICE_IP:~/
scp -r .chat-sessions/vm1/alice ALICE_USER@ALICE_IP:~/alice-vm1
```

On Alice's VM:

```bash
tar -xzf ~/qkdn-chat-source.tar.gz -C ~/
chmod 700 ~/alice-vm1
chmod 600 ~/alice-vm1/*
```

Transfer only Alice's bundle. It contains her private identity key and public peer/KME/CA certificates. Never copy Bob's bundle or the simulator's CA/KME private keys. The archive deliberately excludes bundles, histories and compiled environments; install dependencies on Alice rather than copying `.chat-deps` across machines.

## 3. Network ports

Allow only the required traffic through existing host/VM firewall rules:

| Destination | TCP port | Source |
| --- | --- | --- |
| Alice VM | 9101 | Simulator/Bob host |
| Simulator/Bob host | 9102 | Alice VM |
| Simulator/Bob host | Alice bundle's `kme_port` | Alice VM |

Read the selected KME address/port without printing any key material:

```bash
python -c 'import json; c=json.load(open(".chat-sessions/vm1/alice/client.json")); print(c["kme_host"], c["kme_port"])'
```

ETSI ports are selected per session, so recheck firewall access after restarting. The launcher does not change firewall settings. `--etsi-bind 0.0.0.0` exposes authenticated ETSI frontends; internal KME listeners remain loopback-only. Never disable the firewall wholesale to debug connectivity.

## 4. Launch both parties

On Alice's Ubuntu desktop, replace `SIM_IP`:

```bash
conda activate qkdn-chat
cd ~/qkdn-chat
bash scripts/run_chat.sh --bundle ~/alice-vm1 \
  --listen-host 0.0.0.0 --listen-port 9101 \
  --peer-host SIM_IP --peer-port 9102
```

On the original host, from the simulator checkout, replace `ALICE_IP`:

```bash
conda activate netSquid
bash scripts/run_chat.sh --bundle .chat-sessions/vm1/bob \
  --listen-host 0.0.0.0 --listen-port 9102 \
  --peer-host ALICE_IP --peer-port 9101 --kme-host 127.0.0.1
```

Start both listeners before sending. Bob's KME stays local; Alice uses `SIM_IP` exported in her bundle. The certificate's logical `gateway.local` name remains intentional; certificate pins identify peers even though connections use VM IP addresses. Do not disable certificate checks or edit that logical name to the IP.

## 5. Verify

Pause local SAE consumers initially to isolate the chat experiment. Send one message each way. Check acknowledged/verified messages in both windows and `chat:alice` / `chat:bob` request counts in the dashboard's **Requests** tab. **Relay & logs** shows the selected path and any relay errors. A connection error concerns network/runtime/listener setup; HTTP 503 means the KME was reached but key allocation could not complete.

No cross-VM connection has been verified merely by preparing these files. Both reachable IP addresses and, for remote setup by the assistant, an SSH user/host are still needed.
