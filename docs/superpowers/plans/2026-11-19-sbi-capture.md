# SBI capture implementation plan

> Execute inline using the approved VM B requirements; do not start formal or UE trials.

**Goal:** Gate 1.1.0 saves bounded single-point SBI pcap and complete UTC per-second directional bytes.
**Architecture:** stdlib classic-pcap parser and fixed tcpdump controller in scripts/sbi_capture.py; monitor owns capture in its existing process group. Immutable root snapshot includes this module. Gate adds paths and kernel-drop count without changing existing fields.
**Spec:** User's eight numbered requirements in the current conversation; no new design approval needed.

## Fixed decisions

- br-ogs incoming observation, tcpdump snaplen96, packet-buffered immediate writing, filter IPv4 TCP only between the nine current NF IPs. No socket/config/UE/SCTP changes.
- IP total length is the main byte metric despite truncated storage; TCP payload length is derived from IP/TCP header lengths. Not HTTP/2 bytes; retransmitted payload is included. Retransmission classification is unavailable, represented as blank, not zero.
- Full UTC bins include all72 directed NF pairs, with zero rows and fractional edge coverage. Per-NF TX/RX totals and global source-only total are saved. Exact fractional-window recutting remains possible from raw pcap and parser CLI.
- Capture starts before monitoring start and ends after monitoring end; CSV is filtered to the exact monitoring interval. Metadata records IP mapping, counting rules, BPF, timing, capture statistics and parser coverage. PCAP can retain a small readiness/shutdown margin.
- snaplen96 can include a short encrypted payload prefix; it is not a strict variable-length header-only dump. Fragmented TCP bytes are explicitly unknown; valid IP bytes remain counted.
- capture_drops is the tcpdump kernel drop count; optional interface drops preserved separately and warned. Nonzero drops warn with ok:true. Failed/missing capture or malformed pcap is an operation failure.
- Extra resources.csv entity tcpdump uses one-core CPU percentage and process RSS. Gate initial readiness expects13 entities plus capture_ready.
- No blanket root permission changes. Installer refuses active run; version1.1.0 deployment only after tests.

## Tasks

- [x] Test then implement parser: truncation/IP lengths, ACK/retransmission inclusion, boundaries/zeros, byte-direction accounting, IPv4 fragmentation, malformed pcap, drop-stat parsing.
- [x] Integrate capture lifecycle/readiness/CPU and failure cleanup into monitor. Bound subprocesses and own no detached capture group.
- [x] Add gate fields/version/drop warnings, immutable snapshot/install tests and docs; test root integration locally without UE load.
- [x] Independent review and substantive fixes, then deploy while idle. Notify VM B to initiate10UE60s then100UE60s. Trial sizes/drops/totals and66-run forecast remain pending those trials.

## Verification and deployment record

34unit tests passed:25gate,6SBI,3monitoring. Independent reviewer found a real end-boundary problem in group-wide TERM; fixed with validated collector-only graceful signaling and a live forked regression test. Group kill remains failure escalation. Capture coverage is explicitly checked against post-check times.

Ubuntu tcpdump AppArmor policy required stderr via an anonymous pipe and collector-side log writing. No AppArmor policy changed. Editor-confined local test signaling was replaced by a transient systemd-run test environment. The failed local probe evidence was retained; its one orphan tcpdump was explicitly terminated by the service before rerunning.

Successful no-UE actual NF TLS probe: evidence /var/log/vma-latency-gate/local-sbi-capture-20261119-113443;24packets,13878IPbytes,12614TCPpayloadbytes; zero kernel drops; rawpcap2302bytes and denseCSV22260bytes. All totals independently match tshark over the same interval. This is not a UE workload trial or capacity forecast.

Installed1.1.0 at2026-11-19UTC03:37. Actual installed gate no-UE flows verified via transient service: prepare54.069s→post-check1.164s, prepare26.008s→abort1.891s; post-check returned both SBI paths and capture_drops0. Report /var/log/vma-latency-gate/protocol-identity-selftest-20261119-033820.json. No formal or UE trial was started. Final status classical, core_up:true, maintenance:false,busy:false. No commits made.

Pending external validation: VM B initiates10UE60s then100UE60s; afterwards report actualpcap/CSV sizes,drops,CSV examples,NF totals and66×300s storage forecast. Do not start formal matrix until those are accepted.
