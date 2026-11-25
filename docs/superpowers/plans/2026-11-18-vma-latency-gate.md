# VM A latency gate implementation plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Restricted SSH orchestration of the existing core and monitoring, with one JSON response per invocation.
**Architecture:** A forced-command launcher calls a validated root helper, root-owned runtime snapshot and persisted run state. Local administrator installs reviewed artifacts once; runtime never executes editable repo files.
**Tech Stack:** Python 3.10 stdlib, OpenSSH, sudo, Docker Compose, Linux flock.
**Spec:** docs/superpowers/specs/2026-11-18-vma-latency-gate-design.md (approved by user).

## Global constraints

Four commands only; key source 192.168.83.130; preserve DB/SQN/PKI/SCTP; exit codes 0/1/2/3; no eval; profile classical|pqc; full-match parameter validation. Immutable deployment, bounded child groups, associated monitor ownership. No commits or install before local verification. Actual SSH installation needs local sudo password.

## Review focus

- Hostile command strings and inherited environment cannot execute outside fixed helpers.
- Missing log counters and sampling gaps cannot silently become successful validation.
- Timeout/reboot/stale run state cannot permit a second experiment or kill an unrelated monitor.
- Mutable repo/config/PKI paths cannot be followed by the privileged gate.
- Exact JSON contract and actual TLS verification must survive noisy child output and partial failures.

### Task 1: Protocol and evidence parsing

Files: scripts/vma_latency_gate.py, tests/gate/test_gate.py.
Interfaces: parse_command(str), parse_utc(str), session_summary(log, expected), counters(logs), verify_tls(text, profile).
- [ ] Write table-driven rejection, real lifecycle multiplicity, unknown-counter, TLS-profile tests; run and observe missing implementation failure.
- [ ] Implement pure parsers and run tests.

### Task 2: State machine and bounded execution

Files: scripts/vma_latency_gate.py, scripts/collect-vma-trial.py, tests/gate/test_gate.py.
Interfaces: Gate(config).dispatch(command), JSON result + exit code; monitor --profile/--output-dir; root state per run.
- [ ] Add tests for busy lock, process group timeout, state ownership, foreign IDs, single JSON and mismatched results; observe failures.
- [ ] Implement status/prepare/post-check/abort, evidence and root-only deployment. Add monitor profile selection with compatibility defaults.
- [ ] Run unit suite and monitor regression tests.

### Task 3: Reviewed installation and documentation

Files: scripts/install-vma-latency-gate.py, scripts/vma-latency-gate-launcher, docs/VMA-GATE-INTERFACE.md.
- [ ] Add installation policy tests for forced key fingerprint, sudoers and root-owned deployment path restrictions.
- [ ] Implement idempotent root installer, fixed key, snapshot, configuration validation, local status/rejection/busy/timeout self-tests, rollback guidance; no destructive integration trials.
- [ ] Run tests, Python compile and shell syntax, inspect complete diff and perform final review; fix substantive findings before handoff.
- [ ] Supply one local sudo command; after actual install verify fingerprint/SSH state from saved report. Stateful prepare/post-check/abort integration is deferred to the coordinated 10-UE trial and clearly labeled pending.

## Execution notes

Work in the existing feat/tls-performance-baseline workspace: runtime dependencies and latest diagnostic scripts are untracked here and are used by live experiments. Do not move the running deployment or change branches. The new files are isolated by name; installation uses a separate root-owned snapshot. No user edits are overwritten.
