# Open5GS + QKDN integration progress

Last updated: 2026-11-21

For a fresh clone, see the [full setup runbook](open5gs_qkdn_fresh_setup.md).

## Goal

Integrate QKDN-backed post-quantum security into Open5GS SBI, with the AMF
sharing its container with local QKDN node A and calling the QKDN API directly.
The full end-to-end gNB/UE, PDU Session, and external user-plane path have now
been verified. Remaining work is repeatability, documentation, and any broader
testing assigned to the test team.

## Current state (2026-11-21)

The earlier end-to-end results below were obtained with the experimental
WolfSSL build. The active integration has now been migrated to OpenSSL 3.5.4:
the full Open5GS base compiles with OpenSSL external-PSK callbacks, and the
QKDN AMF runtime image builds and links to OpenSSL/libcurl. The standalone
OpenSSL external-PSK smoke passed both matching-key and mismatched-key cases.
The OpenSSL AMF/NRF pair has **not yet** been started against QKDN, so the
earlier end-to-end SBI and UE results still need to be repeated on this build.

The QKDN SBI profile uses standard TLS 1.3 external PSK authentication, which
does not also authenticate the SBI peer with ML-DSA certificates. The other
SBI links retain the existing ML-DSA certificate profile. See
[`open5gs_qkd_sbi_psk_design.md`](open5gs_qkd_sbi_psk_design.md).

## Completed and observed

- Built and ran the wolfSSL-based Open5GS AMF and NRF images with ML-DSA
  certificates and the QKDN client changes.
- QKDN node A runs in the AMF container. AMF's own startup probe reached the
  local KME over HTTPS/mutual TLS and logged `QKDN KME status probe succeeded
  [HTTP 200]`.
- AMF obtains QKD key grants from SAE-A; NRF retrieves the matching grants
  through SAE-B. The AMF and NRF log matching `[QKDN-PSK]` identity
  fingerprints.
- The AMF completed NRF registration (`NF registered [Heartbeat:10s]`) and
  created NRF subscriptions. This confirms the QKDN-backed AMF-to-NRF SBI TLS
  path is working.
- The full-core containers were reported `Up`. UDR and PCF initially restarted
  because MongoDB was stopped. Starting the existing `db` container restored
  MongoDB access, and both UDR and PCF subsequently logged `initialize...done`.
- UERANSIM gNB reached AMF over SCTP on the `open5gs` Docker network and NG
  Setup succeeded. After restarting the missing AUSF, UDM, NSSF, and SMF
  services, the UE completed Authentication and Registration.
- AMF restart dropped the gNB's SCTP association. Restarting gNB restored NG
  Setup.
- The certificate-authenticated WolfSSL SBI server cipher fix was rebuilt and
  deployed to AMF. Afterward the UE completed registration and PDU Session
  establishment successfully; UERANSIM reports TUN interface `uesimtun0` with
  address `10.45.0.37`.
- The UE sent four ICMP packets from `uesimtun0` to the UPF session gateway
  `10.45.0.1`; all four were received (0% loss). User-plane connectivity
  through the UPF to external IP `1.1.1.1` was also verified: four packets
  received, 0% loss, average RTT about 49.8 ms.
- The earlier full-core AMF and NRF container names were
  `open5gs-wolfssl-qkdn-pilot-amf-1` and
  `open5gs-wolfssl-qkdn-pilot-nrf-1`.

## Current deployment limitation

The full-core Compose overlay intentionally has no host port mapping for
`38412/SCTP`. In this WSL2 environment, Docker cannot program SCTP DNAT because
the running Microsoft WSL2 kernel has no `xt_sctp` module:

```text
modprobe: FATAL: Module xt_sctp not found in directory
  /lib/modules/5.15.167.4-microsoft-standard-WSL2
```

Switching to `iptables-legacy` did not resolve it. AMF still starts its NGAP
listener inside the container (`ngap_server() ...:38412`), and the AMF/NRF SBI
path works. An external gNB cannot currently reach that SCTP listener through a
published WSL host port.

A containerized gNB reaches AMF directly over the `open5gs` Docker network,
using the `amf.open5gs.org` alias and port 38412/SCTP. The UERANSIM overlay at
`docker-open5gs/compose-files/basic/docker-compose.pqc-mldsa-qkdn-ueransim.yaml`
builds UERANSIM v3.2.7 locally from upstream source and has passed NG Setup, UE
Registration, PDU Session, and external ICMP reachability. A gNB outside that
Docker network will need a Docker host/kernel with SCTP DNAT support or another
working SCTP path.

## Next objectives

1. Have the test team repeat the fresh setup on a clean clone/host.
2. Optionally validate DNS and TCP/application traffic through the UE tunnel.
3. Keep checking that SBI activity continues to use matching QKDN grant
   fingerprints at AMF and NRF during additional test scenarios.

## Useful current checks

```bash
sudo docker ps
sudo docker logs --tail 100 open5gs-qkdn-pilot-amf-1
sudo docker logs --tail 80 open5gs-qkdn-pilot-nrf-1
```

Expected AMF evidence includes `QKDN KME status probe succeeded`,
`[QKDN-PSK] AMF grant identity fingerprint=...`, and `NF registered`.
The NRF should log matching `[QKDN-PSK] NRF grant identity fingerprint=...`
values.

## Workspace handoff note

The implementation, Compose overlays, and pilot documentation include
uncommitted tracked and untracked changes. Before rebuilding or cleaning the
workspace, inspect `git status --short` and preserve the current source state.
The successful container state is on the user's WSL Docker daemon; a new
session should re-check `sudo docker ps` rather than assume containers survived
a restart.
