# VM A gate 1.1.1 implementation and deployment

本文件保留 VM A 的實際部署與維運說明。VM B 的協定與實驗工具規格保留在 [VMA-GATE-INTERFACE.md](VMA-GATE-INTERFACE.md)，兩份文件各自保留，不互相覆蓋。

## 正式量測部署的版本對應

2026-11-25 已唯讀比對目前部署：6 個 runtime 腳本、已安裝 launcher 與 root helper 均與本 repo 的對應檔案逐位元相同。完整 deployment manifest SHA-256：

`d6faf09c436058566cbce296d30894fbc6d6da83bcdd64c71d554d1993d2edfc`

比對表見 [VMA-GATE-1.1.1-CODE-MANIFEST.json](deployment/VMA-GATE-1.1.1-CODE-MANIFEST.json)。完整 manifest 共62項，部署端檢查全部符合；repo只收錄程式碼對應與完整manifest本身的digest，私鑰、PKI及環境設定不納入。

兩個正式系列的部署程式可對應到此次新增 VM A 原始碼的 commit；ctrl-on 前36場使用1.1.0，後30場與standard全部66場使用1.1.1。1.1.1只將TLS probe的stdout/stderr分流及同步版本標籤；NF映像、TLS profile與SBI計數方法沒有改。舊版驗證程式與manifest保留在ctrl-on證據包的incident目錄中，本次不更動任何既有證據。

**`status.git_commit` 的語意：**它讀取 `/opt/vma-latency-gate/source-commit.txt`，不是即時讀 repo HEAD。目前值仍為 `55258a481b285e5a410834e4e00bf9ef28c43342`，代表當初部署時的Git基底；當時尚未提交的部署程式由manifest及本次程式快照補足。單純commit、rebase或push不會改變它。只有明確重新部署才會更新；不要為了讓它等於新HEAD而改寫歷史證據或部署標記。


Implementation of the VM B handoff summary approved on 2026-11-18. VM B's unpublished original document was not available; this document fixes response types for integration. No workload is started by this gate.

## Installation on VM A

From the repository root, run locally:

```bash
sudo python3 scripts/install-vma-latency-gate.py
```

Requires an idle core, Docker/Compose and existing RSA/ML-DSA PKI. Installs openssh-server if absent, a dedicated `vma-gate` account, forced command `/usr/local/bin/vma-latency-gate` and fixed root helper `/usr/local/libexec/vma-latency-gate-root`. No ordinary sudo or Docker group permission is given. The supplied VM B key must hash to `SHA256:F4wLxxCS6OjYKfGAHilcPolwj1nLuLGWWcGPTnKyLio`; only source `192.168.83.130` may use it. Private key remains on VM B.

For a fresh SSH installation, only `vma-gate@192.168.83.130` is allowed by the installed sshd config. An existing SSH server retains its other-user policy. This installation never disables UFW; if UFW is active, it adds only a source-limited TCP/22 rule. Host key fingerprint is generated/read on VM A and included in the installation report; do not guess it or bypass host-key checking.

Deployment snapshot, PKI, environment and Compose/config are root-owned under `/opt/vma-latency-gate`. Runtime never executes editable repo files. Root state and action lock are under `/var/lib/vma-latency-gate`; results are under `/var/log/vma-latency-gate/<run_id>/`. The public installation summary is `/var/log/vma-latency-gate/installation-report.json`. Detailed run directories require local sudo for review/export. Source commit is recorded; uncommitted reviewed code/config is represented by the root-owned SHA256 manifest. Updating the repo does not update the installed deployment: local administrator must reinstall while no gate run is active.

Installation validates both Compose profiles, sudoers and sshd config, then executes status/rejected commands/busy paths through the real `vma-gate → sudo → root helper` path. Unit tests from a root-owned copy exercise timeout and lifecycle cases. The installation does not recreate the core or run successful prepare/post-check/abort workflows; those remain for the coordinated 10-UE trial. Do not describe local rejection tests as a completed end-to-end experiment.

## Calling from VM B

After pinning the reported VM A host key, use the dedicated private key:

```bash
ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -i /path/on/vmb/to/private_key vma-gate@192.168.83.133 status
ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -i /path/on/vmb/to/private_key vma-gate@192.168.83.133 'prepare classical trial-10ue-001'
ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -i /path/on/vmb/to/private_key vma-gate@192.168.83.133 'post-check trial-10ue-001 2026-11-18T14:00:00Z 2026-11-18T14:01:10Z 60'
ssh -T -o BatchMode=yes -o IdentitiesOnly=yes -i /path/on/vmb/to/private_key vma-gate@192.168.83.133 'abort trial-10ue-001'
```

Times above are syntax examples, not real readiness or workload timestamps. `post-check` end must include all UE switch-off/session cleanup, not just the measurement window. Check exit status and JSON before moving to the next stage. SSH transport failure is distinct from a gate JSON failure. Disable client-side automatic retries of prepare: first call status and resolve the active run locally or abort it using the same run_id.

One JSON object on stdout; diagnostics and container output go to evidence. Exit codes: 0 completed action, 1 VM A execution failure/timeout, 2 invalid/disallowed command or run ID, 3 another action owns the lock. Failure object is `{ "ok": false, "error": "..." }`, optionally with `error_type`. No shell, SFTP, forwarding or TTY is available.

Only ASCII single spaces separate tokens. Profile is exactly `classical|pqc`; run_id matches `^[a-z0-9][a-z0-9-]{5,80}$`; UTC is valid `YYYY-MM-DDTHH:MM:SS[.fraction]Z` (1–9 fractional digits); expected sessions matches `^[0-9]{1,7}$`. Reject extra arguments, quotes inside the remote command, shell operators, newlines and calendar-invalid dates.

## Response contracts

Every successful action response includes `verb` equal to the requested action. `prepare`, `post-check`, and `abort` also include `run_id` exactly equal to the validated request. Validated requests retain these identity fields on operation failures and busy responses as well. Stored per-run response JSON includes the same fields. Rejected, unparseable requests need not echo untrusted identifiers.

### status

`ok: bool`, `gate_version: str`, `vma_utc: str`, `current_profile: str|null`, `core_up: bool`, `maintenance: bool`, `busy: bool`, `git_commit: str`, `warnings: list[str]`.

Status does not take the exclusive action lock; it reports lock ownership. `current_profile` describes observed NF environment; actual TLS cryptography is verified during prepare. `core_up` means all eleven expected containers are running, not a UE attach health check.

### prepare <profile> <run_id>

Requires no active run, no external collector, maintenance off, and full-log evidence that the previous core is empty. Existing zero counters are checked; a full startup marker with no UE activity can establish a fresh-core baseline. Unknown counters are never silently assumed zero. Preserves all previous container logs before recreation, uses existing volume/project ownership checks, keeps DB/SQN and verifies TLS/host bindings/UPF advertise. Subscriber inventory is read-only and exposes IMSIs only.

Response:

- `ok: bool`, `profile: str`, `profile_verified: bool` (only true after actual successful matching TLS handshake).
- `ready_utc: str` (UTC with Z).
- `tls_evidence: {file: str, protocol: str, group: str, signature: str, verification: str}`.
- `baseline: {amf_registered_ues: int, amf_sessions: int, smf_sessions: int, upf_sessions: int, zero: bool}`.
- `subscribers: {count: int, first: str, last: str}`; full actual list is `imsis.txt` in evidence.
- `monitoring: {started_utc: str, until_utc: str}`.
- `evidence_dir: str`, `warnings: list[str]`.

Monitoring envelope is 1800 seconds. All UE activity and final cleanup must finish within this envelope. Guest inhibition does not prevent physical host/VMware suspension. Reusing a run_id, even after completion, is refused. A failed prepare remains blocked until aborted; abort never claims a damaged core is ready.

### post-check <run_id> <t0_utc> <end_utc> <expected_sessions>

Window is `[t0,end)`, at or after readiness, not in the future, no longer than 1800 seconds and inside monitoring coverage. Core container identities must match prepare. Lifecycle uses SMF IMSI/IP counters with multiplicity, including recycled IPs. Missing/unbalanced events and wrong expected totals are retained; do not remove failed samples.

Response:

- `ok: bool` (audit execution completed, not workload passed).
- `sessions: {established: int, released: int, paired: int, expected: int, match: bool, unmatched_established: list, unmatched_released: list}`.
- `counters_after: {amf_registered_ues: int|null, amf_sessions: int|null, smf_sessions: int|null, upf_sessions: int|null, zero: bool}`.
- `distinct_imsis: int`.
- `core_errors: list[{nf: str, line: str}]` for ERROR/FATAL.
- `tls_new_handshakes: int` (completed-handshake log events during selected window, not TCP count or timing).
- `resources_file: str`, `evidence_dir: str`, `warnings: list[str]`.
- Since1.1.0: `sbi_bytes_file: str`, `sbi_pcap_file: str`, `capture_drops: int` (tcpdump kernel drops).

Count mismatch/nonzero counters returns `ok:true`, `match/zero:false`, exit 0; VM B must treat this as an unsuccessful run. Docker failures, missing monitoring coverage, clock jumps or collector errors return `ok:false`, exit 1. Unknown counters are null and zero:false. Session removal logs establish logged lifecycle pairing; they do not independently prove absence of allocator/memory leaks.

### abort <run_id>

Stops only the associated monitor, attempts best-effort current log preservation, marks run aborted and leaves core/DB/UE traffic unchanged. Returns `ok`, `run_id`, `evidence_dir`, `warnings`. Evidence collection/monitor stop failures return `ok:false`, exit 1 while archiving the recovery outcome. An unavailable/foreign process is never killed. An owned monitor that cannot finalize in 30 seconds is killed as a group and marked incomplete. A subsequent prepare still checks all monitors and core cleanup before proceeding.

## Bounds and recovery

Action timeouts: status 15 s; prepare 300 s; post-check 120 s; abort 90 s. Expected normal durations before SSH integration: status 1–5 s, prepare 30–120 s (VM B observed 67 s on 2026-11-18; not a guaranteed bound), post-check/abort 5–40 s. These are estimates; actual per-action timings must be recorded during the first integrated run.

For maintenance:

```bash
sudo touch /var/lib/vma-latency-gate/maintenance
# Remove only after maintenance and core health checks:
sudo rm /var/lib/vma-latency-gate/maintenance
```

If installation fails during its local checks, it leaves maintenance enabled. Inspect the printed error and `/var/log/vma-latency-gate/` before allowing remote prepare; reinstall after fixing the cause. Do not delete active state to get around a failed action; use abort and diagnose the preserved logs.

Rollback access locally: remove `/etc/ssh/authorized_keys/vma-gate` and `/etc/sudoers.d/vma-latency-gate` first to revoke remote/root access, then remove `/etc/ssh/sshd_config.d/00-vma-latency-gate.conf`, run `sudo sshd -t`, and reload ssh. Preserve evidence, root snapshot and DB until reviewed. Do not remove other users' SSH keys or disable a pre-existing SSH service. If removing a fresh-install AllowUsers restriction, review the resulting SSH access policy before reloading.


## SBI capture, introduced in1.1.0

Each prepare starts tcpdump on `br-ogs`, incoming direction only, snaplen96,4MiB capture buffer and immediate packet-buffered writing. BPF selects IPv4 TCP whose source AND destination are distinct members of the nine actual SBI NF IPs for that run. MongoDB, UPF/PFCP/GTP-U and external endpoints are excluded. The original pcap is `monitor/sbi.pcap`; snaplen96 can retain a short encrypted payload prefix and does not mean strictly variable-length headers only. Original lengths are calculated from IP/TCP headers, not the96stored bytes. Packet counts reflect the host bridge observation, including possible host offload segmentation/coalescing; no offload setting is changed.

`monitor/metadata.json` records `nf_ip_map`, capture BPF/interface/direction/snaplen, ready/stop-requested/stopped timestamps, final tcpdump statistics, counting rules and analysis totals. Capture becomes ready before monitoring starts. Graceful shutdown signals only the collector, which records the monitoring end before stopping tcpdump. Force termination remains a group operation and is marked incomplete. No timeout or unexpected capture exit is reported as a complete successful capture.

Outputs:

- `monitor/sbi-bytes.csv`: UTC-second bins, all72directed NF pairs per bin, including zeros. Columns `utc_bin,src_nf,dst_nf,packets,ip_bytes,tcp_payload_bytes,retransmissions,tcp_payload_unknown_packets,bin_coverage_s`.
- `monitor/sbi-nf-totals.csv`: each NF's TX and RX packet/IP/TCP-payload totals over the monitoring interval.
- `monitor/sbi-summary.json`: exact interval and global source-only totals plus per-NF totals; summing TX equals global IP total, summing RX is a second view of the same traffic. Never add TX+RX as the global total.
- `monitor/tcpdump.log`: readiness and final capture/kernel/interface drop statistics.
- `monitor/resources.csv`: additional entity `tcpdump`; CPU100%=one logical CPU, memory_raw_bytes=process RSS; unused memory columns empty. Existing rows retain their definitions.

Main `ip_bytes` counts IPv4 total length, including IP/TCP headers, ACKs, TLS handshake/application/closure traffic and retransmitted packets. Auxiliary TCP payload subtracts IP/TCP header lengths; it is not HTTP/2 application bytes and does not deduplicate retransmissions. Retransmission classification is not implemented; the `retransmissions` field is blank, not zero. Fragmented TCP packets retain valid IP bytes but their auxiliary payload is unknown; affected totals are null/blank with a count and warning.

CSV covers the entire exact monitoring interval [metadata.start_utc,metadata.end_utc), not only the post-check interval. First/last UTC bins can be fractional; bin_coverage_s records this. Raw pcap can include a small capture-readiness/shutdown margin outside that interval. `sbi-summary.json` totals are for the full monitoring interval, not automatically [t0,t0+300s). post-check arguments are unchanged; no SBI post-check-window total is returned.

For exact formal intervals with fractional T0, do not merely filter UTC bin labels: the boundary bin can contain packets on both sides. Re-cut the raw pcap using the shipped parser:

```bash
python3 scripts/sbi_capture.py --pcap /exported/run/monitor/sbi.pcap \
  --metadata /exported/run/monitor/metadata.json \
  --start <t0_utc> --end <t0_plus_300s_utc> --output /analysis/run-formal-window
```

`capture_drops` in post-check is the final tcpdump kernel-drop count. A reported nonzero kernel or interface drop produces a warning without changing ok:true for a completed audit. Missing statistics, capture failure, parser error or insufficient capture coverage fails the action; absence of an optional interface counter is unknown, not silently measured zero. Do not infer drops from packets_received_by_filter minus packets_captured.

Before formal66runs, VM B must initiate a10UE/60s trial and then100UE/60s trial through gate. VM A will report per-run pcap/CSV sizes, drops, CSV examples, NF totals and revised storage estimate after those trials. Local no-UE NF TLS probe independently matched tshark totals, but is not a replacement for these workload trials.


## Patch1.1.1: probe stream separation

OpenSSL s_client -brief diagnostics use stderr, whereas stdout may contain decrypted HTTP/2 SETTINGS from the server. Keep stderr in the handshake proof and stdout in a separate binary file; merged output can nondeterministically prefix a diagnostic line and cause a false strict-regex rejection. Per-run tls-probe-application.bin preserves stdout separately. TLS/CA/hostname validation remains strict. No NF images, cryptographic settings or SBI accounting changed. Incident audit retained36completed formal cases and11successful pqc→classical transitions with matching TLS/group evidence; the rejected37th attempt remains archived and requires a fresh run_id when resumed.
