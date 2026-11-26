# QKDN refresh-horizon deployment and acceptance record

- [x] Preserve the failed VM B trial evidence; verify the exact upstream5f624e1 object and merge without touching frozen historical deployments.
- [x] Run focused expiry/generation tests13, expanded QKDN tests39, and gate regression43.
- [x] Repackage QKDN in a new root-owned directory, retaining original persistent volumes, runtime image and PKI mounts; pin all assigned configuration/source hashes. NF images remain891d36c.
- [x] Validate manager refresh_ahead900/horizon1200; fill all36 links and record72 endpoints every60s for at least3600s with no enc_keys consumption. All4392 idle endpoint samples were positive, minimum25600 bits.
- [x] Run qkd10UE≥300s;300 sessions paired and zeroed,100 psk_ke, no key failures or capture drops.
- [x] Run mixed10UE diagnostic and preserve its round24 AMF→UDM timeout failure;239 established/230 released,9 residual sessions. Key/KME failures0; cause unconfirmed.
- [x] Preserve failure resources/logs, rebuild only NF runtime state and perform one unchanged mixed repeat;300 sessions paired/zeroed,97 psk_dhe_ke, no key failures or capture drops.
- [x] Verify final health, image pins, host bindings and counters; report persistent final manager full-status RPC connection closure separately from healthy Docker probes.
- [x] Produce honest handoff with both open findings, retain historical records and keep formal readiness false. No NF code modification or protocol-size change.

Artifacts: `/home/andy/Documents/qkd-generation-validation-20261127/REPORT.md`, `VM-B-HANDOFF.txt`, `final-outcome.json`. VM B must investigate the SBI timeout and manager full-status RPC issue before choosing a new formal plan. Optional gate §9.1 fields remain unimplemented.
