# Grant expiry correction deployment and acceptance

Requested specification: QKD-PERFORMANCE-INTEGRATION §6.9 and VMA-GATE-1.2 §9 at 3a2b347.
Use isolated feat/qkd-expiry-validation, merging upstream fixes and 0ed3e6f. No formal matrix.

- [x] Preserve incident/deployment manifests and old images, retain QKDN state volumes and PKI.
- [x] Run qkd-slot and QKDN expiry/audit units; build one newly tagged NF batch from a recorded commit.
- [x] Repackage QKDN assigned bundles with new source and window300, preserving private identity and old persistent pools;
      diagnose actual stdout redirection and verify safe audit via Docker logs. Capture image/config/source hashes.
- [x] Add gate 1.2.1 provenance, NF expiry policy and post-check discard/reason/source counters with regression tests;
      freeze root-owned configuration and install transactionally, without changing SSH authorization.
- [x] Verify four TLS profiles, remaining30s/60s reuse, retained pool operated≥1h, and qkd/pqc-qkd ten-UE≥300s cycles.
- [x] Check no dec_keys failures/fallback, safe logs, lifecycle pairing, capture drops, then report IDs/hashes and remaining VM B trials.

Preserve old plan def7eb85c3ee and its 14 completed runs as a separate version; never overwrite/reclassify old response JSON.

Acceptance: gate 43 tests; QKDN 30 tests; C slot/TLS and all 3 PSK smoke scenarios pass.
Short grants: 180 sessions, 211 expiry discards, zero failures. qkd/pqc-qkd: 300 sessions each, 104/95 successful PSK handshakes, zero dec_keys failures or capture drops.
Final current profile pqc-qkd; source gate16b7baf, NF/bundle891d36c. Raw local artifacts remain outside Git in qkd-expiry-validation-20261127.
Earlier local timeouts/teardown failures retained; cause unconfirmed. Final acceptance used original Docker stats collector; candidate is not deployed.
