# QKDN Regression Environment Setup and Validation

**Date:** 2026-11-13  
**Project:** `open5gs-pqc-nfv/qkdn`  
**Deployment:** `qkdn-migrate`  
**Result:** **9/9 default regression tests passed**

## Scope

This record documents the environment changes and troubleshooting required to run the distributed QKDN regression suite. The changes described here concern the test environment, **not changes to QKDN protocol or application logic**. Passing the QKDN tests does **not** mean Open5GS SBI has already been integrated with QKD-derived TLS keys.

## Environment and problems resolved

| Issue | Cause | Resolution |
| --- | --- | --- |
| Chat bundle certificate generation failed | Host OpenSSL 3.0.2 did not support `ML-DSA-65` | Generate bundle inside `qkdn-simulation:local`, which has OpenSSL 3.5.8 |
| Regression runner needed to manage containers | Base image did not include Docker CLI / Compose | Create `qkdn-regression:local` with Docker CLI and Compose v2 |
| `chat_persistent` failed immediately | Container Python lacked `cryptography` | Bootstrap pip for `/opt/python/bin/python3`; install `cryptography==46.0.3` |
| `chat_worker_failure` failed | Temporary directory inside regression container was not at the same absolute path on Docker host | Set `TMPDIR` to a directory inside the repository mounted at the **same absolute path** on host and runner |
| Host-created `dist/` files were not writable | Files/directories created by root-owned Docker processes | Create the shared temp directory with appropriate permissions; avoid broad ownership changes |

### Verified versions

- `qkdn-simulation:local`: Python linked to **OpenSSL 3.5.8**; supports ML-DSA-65.
- Host `.venv` Python: linked to **OpenSSL 3.0.2**, unsuitable for these PQC TLS tests.
- Regression image Python dependency: `cryptography==46.0.3`.
- Regression image Docker CLI: **29.1.3**; Docker Compose **2.40.3** (versions observed during verification).

## Regression Dockerfile

Create `qkdn/Dockerfile.regression`:

```dockerfile
FROM qkdn-simulation:local

USER root

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        docker.io \
        docker-compose-v2 \
        python3-pip \
        python3-venv \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# /opt/python is a custom Python installation, separate from Ubuntu's Python.
RUN curl -fsSL https://bootstrap.pypa.io/get-pip.py \
    -o /tmp/get-pip.py && \
    /opt/python/bin/python3 /tmp/get-pip.py && \
    rm /tmp/get-pip.py

RUN /opt/python/bin/python3 -m pip install --no-cache-dir \
    "cryptography==46.0.3"

WORKDIR /workspace
ENTRYPOINT ["/opt/python/bin/python3"]
```

Build and verify:

```bash
cd ~/open5gs-pqc-nfv/qkdn
sudo docker build -f Dockerfile.regression -t qkdn-regression:local .
sudo docker run --rm qkdn-regression:local \
  -c "import ssl, cryptography; print(ssl.OPENSSL_VERSION, cryptography.__version__)"
```

> Reproducibility note: `get-pip.py` is fetched at build time and is not pinned to a checksum. For a fully reproducible CI build, pin the bootstrap artifact and package dependencies.

## Generate the chat bundle

The main deployment was already generated and started as `dist/qkdn-migrate/compose.json`. Generate the chat bundle using the PQC-capable image:

```bash
cd ~/open5gs-pqc-nfv/qkdn
sudo docker run --rm \
  --entrypoint /opt/python/bin/python3 \
  -v "$PWD:$PWD" -w "$PWD" \
  -e OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf" \
  qkdn-simulation:local \
  -m distributed_qkdn.clients.chat prepare \
  --compose dist/qkdn-migrate/compose.json \
  --output dist/qkdn-chat
```

`dist/qkdn-chat` contains **private keys and certificates** (`identity.key`, CA keys, etc.). **Do not commit this directory or any generated secrets.** The `prepare` command expects its output directory not to exist; do not overwrite a working bundle unnecessarily.

## Run the complete default regression suite

The crucial setting is `TMPDIR`: the worker-failure test creates a temporary directory and passes its absolute path to the host Docker daemon as a bind mount. The host and regression container must resolve that path to the same directory.

```bash
cd ~/open5gs-pqc-nfv/qkdn
sudo mkdir -p dist/regression-tmp

sudo docker run --rm \
  --network host \
  --entrypoint /bin/bash \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD:$PWD" \
  -w "$PWD" \
  -e TMPDIR="$PWD/dist/regression-tmp" \
  -e OPENSSL_CONF="$PWD/distributed_qkdn/config/openssl.cnf" \
  -e QKDN_PYTHON=/opt/python/bin/python3 \
  qkdn-regression:local \
  scripts/run_distributed_regression.sh \
  --compose dist/qkdn-migrate/compose.json \
  --bundle dist/qkdn-chat \
  --start-required
```

**Security/operational note:** Mounting `/var/run/docker.sock` gives the test container powerful control over the host Docker daemon. Run only trusted repository code. The regression suite deliberately restarts or disrupts QKDN services; do not run concurrent tests or production workloads against the same deployment.

### Standalone worker-failure test

To isolate the worker-failure check, use the same Docker invocation but replace the final command with:

```bash
scripts/run_distributed_chat.sh check-worker-failure --bundle dist/qkdn-chat
```

This check passed both allocation and retrieval worker-kill scenarios, including explicit fresh sessions after each failure. It does **not** assert automatic recovery: the failed session must not retry or restart automatically.

## Final regression results

Successful run: **2026-11-13 13:45 UTC**, summary at:

```text
dist/regression/20261113T134540Z-cca47abf/summary.json
```

| # | Test | Result |
| --- | --- | --- |
| 1 | `relay_graceful_restart` | PASS |
| 2 | `reservation_crash` | PASS |
| 3 | `relay_crash_recovery` | PASS |
| 4 | `relay_orphan_recovery` | PASS |
| 5 | `inventory_recovery` | PASS |
| 6 | `chat_persistent` | PASS |
| 7 | `chat_relay_outage` | PASS |
| 8 | `chat_worker_failure` | PASS |
| 9 | `chat_load` | PASS |

**Total: 9/9 passed.** The default regression suite passed under the configuration above. Optional regression scenarios were not part of this run.

## Git hygiene and handoff

Commit the documentation and `Dockerfile.regression`, but **not** generated deployment state, private keys, test output, or temporary directories.

Before staging, inspect:

```bash
git status --short
git check-ignore -v dist/qkdn-chat/alice/identity.key dist/regression-tmp || true
```

Ensure `.gitignore` excludes generated artifacts (adapt to existing repository rules):

```gitignore
/qkdn/dist/
```

If this file is located within the `qkdn` repository root instead, use `/dist/`. Do not replace the existing `.gitignore` wholesale.

Stage only reviewed files, for example from the `qkdn` directory:

```bash
git add Dockerfile.regression QKDN_REGRESSION_SETUP.md
git diff --cached --stat
git diff --cached --check
git commit -m "docs: record PQC QKDN regression setup and 9-test validation"
git push -u origin "$(git branch --show-current)"
```

If the repository root is the parent directory, prefix the staged paths with `qkdn/` or run `git add` from `qkdn` as above. Confirm the intended branch and remote before pushing. Do not commit generated certificates, `dist/`, or secrets.

## Remaining work

- Optionally run extended regression scenarios (controller restart, channel updates, configuration recovery, mesh).
- Design and test the separate Open5GS SBI/QKD-derived key integration.
- Consider pinning image build inputs and integrating the default regression suite into CI.
