# VM A restricted SSH latency gate design

Status: approved by user; implementation and local unprivileged tests prepared, privileged installation pending. User supplied protocol is authoritative.

## Purpose and interface

VM B at 192.168.83.130 may automate status, prepare, post-check and abort on VM A at 192.168.83.133. Preserve DB volumes, subscriber SQN, images, certificates and SCTP configuration. No arbitrary command, Docker socket access or general sudo is granted. Four commands and JSON/exit-code contract follow the supplied VMA-GATE-INTERFACE summary. The actual VM B document has not been read because it is not available locally or pushed.

## Approach

Use a dedicated account vma-gate, root-owned authorized_keys and forced command /usr/local/bin/vma-latency-gate. A minimal unprivileged launcher passes SSH_ORIGINAL_COMMAND as a single argument to a root-owned helper via an exact sudoers rule. The helper validates complete argument count, command, profile, run_id, dates and integer values using full matches; never eval or a shell command string. Root code revalidates everything. The key is restricted to source 192.168.83.130 with restrict. Account has no password login and no supplementary Docker/sudo group. A usable shell is required for OpenSSH forced-command execution; interactive shell is blocked by the key restrictions.

Alternatives: running editable repo scripts under root would allow the limited credential to execute mutable privileged code; allowing Docker access would grant much broader control. Both conflict with the requested restriction. The chosen implementation is a root-owned deployment snapshot of only reviewed gate/runtime scripts and Compose/config dependencies, refreshed only by explicit local administrator installation. Runtime PKI remains private and root-readable. Root state and locks must also have root-owned parent directories; evidence exported to validation-results contains no private keys or MongoDB credentials.

## State and actions

State is root-owned under /var/lib/vma-latency-gate; deployment under /opt/vma-latency-gate; lock in the root-only state directory. A maintenance sentinel blocks prepare. Exclusive nonblocking flock protects operations; status reports busy without changing an operation. Retain one active run, reject run_id reuse and cross-run post-check/abort, and refuse another prepare until the preceding run is finalized. Recovery after timeout never silently marks ready.

prepare validates cleanup before changing containers, snapshots prior logs, recreates the requested profile using the existing ownership/volume checks, verifies actual TLS handshake group/signature/certificate and published ports/advertise, confirms subscriber IMSI inventory, saves baseline and starts bounded monitoring. profile_verified is based on measured handshake, not requested profile or image tag. Missing cleanup evidence fails closed. Initial zero baseline may be accepted only with explicit evidence that current containers have had no UE sessions; no absent counter is silently treated as zero. The subscriber query is read-only and omits keys/SQN.

post-check uses [t0,end) in UTC; end must include VM B cleanup, not merely the 60-second load end. Validate ordering, run association and reasonable window bounds before reading logs. Count SMF allocations and removals by IMSI/IP with multiplicity, report unmatched events, final AMF/SMF/UPF logged counters, distinct IMSIs and NF ERROR/FATAL. Freeze monitoring while original containers still exist and preserve all logs. Workload mismatch returns ok:true with match/zero:false; missing required evidence, Docker failure or collection failure returns ok:false. Unknown counter is null plus warning and zero:false. TLS count means completed-handshake log events in the selected window, not inferred TCP connections or handshake duration.

abort only stops this run's monitor and saves current logs/state. It does not stop UE traffic, remove containers, rebuild or erase data. A prepare timeout terminates its child process group and inhibits a subsequent experiment until health is rechecked; abort remains available for evidence recovery.

## Monitoring and bounds

Extend collector to accept either validated classical or pqc; original collector currently accepts classical only. Associate monitor process identity and evidence directory with run state; never kill processes using broad name patterns. Fixed maximum monitoring envelope: 1800 seconds, recorded until_utc; longer experiments require an explicit interface revision. Per-action limits proposed: status 15 s, prepare 300 s, post-check 120 s, abort 90 s. These are timeouts, not claimed measured execution times. All subprocess output goes to evidence/stderr; stdout is exactly one JSON object including failures. Exit 0 success, 1 operation failure/timeout, 2 invalid/disallowed command, 3 busy. Existing core preparation usually took roughly 20–40 seconds in saved runs; automated timing must be measured during installation checks.

## Installation and verification

Install openssh-server if absent, enable service, obtain actual Ed25519 host fingerprint and verify supplied VM B key fingerprint before adding it. Preserve existing sshd config and authorized keys. Validate sshd configuration and sudoers with sshd -t / visudo -cf before activation. Source limit is the supplied NAT address; no general firewall reset. Installation requires a single local sudo operation, with exact files and rollback instructions reviewed first.

Tests: malformed/injection/extra arguments rejected without side effects; ISO dates and bounds; status single JSON; contention exit 3; timeout process-group cleanup; matching and mismatching session lifecycle; unknown counters; foreign/reused run IDs; both TLS profiles verified from output; monitor ownership; child noise cannot corrupt JSON; root deployment and sudo policy cannot be rewritten by vma-gate. Root integration runs status and rejected commands first. prepare/post-check/abort integration occurs only during an idle coordinated trial, never fabricate session results. VM B then validates status and forbidden commands over SSH and runs the agreed 10 UE/60 s trial.

## Current observations

Read-only host checks: ssh.service does not exist, sshd not found, Ed25519 host key absent, /home/andy/.ssh absent. Local sudo needs a password. No SSH installation, key authorization, sudoers or core changes have been made for this gate.

## Pending review

Design approved. VM B should supply the full unpublished interface document to reconcile exact JSON value types and optional fields before integration; the supplied summary suffices for implementing a conservative initial contract with documented types.
