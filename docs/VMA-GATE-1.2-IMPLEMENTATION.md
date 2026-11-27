# VM A gate 1.2 實作與部署

本實作對應 `docs/VMA-GATE-1.2.md`（edadfd5）。程式位於獨立分支
`feat/vma-gate-1.2`，不修改已凍結的 `feat/tls-performance-baseline`。
本機驗收不是正式效能量測；VM B 的四組 10 UE / 60 s 自動驗收仍須另行執行。

## 版本與路徑

- NF 映像建置 commit：`b1dae1b8a871d741ba436f8cfcd545aaec898166`；四組共用同批 image ID。
- gate 程式 commit 另由 `gate_source_commit` 回報，與 `git_commit`（映像建置）分開。
- SSH launcher 與 sudoers／authorized_keys 不變；root helper 為 `/usr/local/libexec/vma-latency-gate-root`。
- root 擁有的固定 runtime：`/opt/vma-latency-gate12/runtime/`。
- 設定：runtime 下的 `gate12.json`，指定 image ID、四份 Compose、KME 身分與固定政策。
- state：`/var/lib/vma-latency-gate12/`；證據：`/var/log/vma-latency-gate/<run_id>/`。
- 安裝報告：`/opt/vma-latency-gate12/installation-report.json`；檔案 hash：同目錄 `manifest.json`。

## 固定實驗政策

只重建新部署的 9 個 SBI NF 與 UPF，不重建 MongoDB，不啟動舊核心。
Compose project 為 `qkd-perf-validation`，容器為 `qkd-perf-*`。
四組全部使用 `OPEN5GS_SBI_CONN_MAX_AGE_S=60`、fresh_per_request=0，
啟動延遲 NRF 0 秒、其餘 SBI NF 10 秒。QKDN manager 與 9 個 KME 四組均保持執行。
AMF 的 SBI 網路保留 `gw_priority=100`，發布 38412/sctp；UPF 發布 2152/udp，
對外位址固定為 192.168.83.133。

`prepare` 驗證實際握手日誌；classical／pqc 另用 CA 與 hostname 驗證的 OpenSSL probe
確認實際簽章。probe 的 application stdout 保持原始 bytes，diagnostics 從 stderr 分開保存。
QKD 類的簽章為 none、verification 為 psk，不將設定值推算成觀測證據。

## 統計與證據

- `resources.csv`：核心各 NF、host、tcpdump 與 tcpdump-km。
- `qkdn-resources.csv`：manager 與 9 個 KME，與核心資源分開。
- 容器 CPU 100% 代表一個邏輯 CPU；host 100% 代表全機。容器記憶體提供 cgroup usage
  與扣除 inactive_file 的 working-set estimate，不能稱為程序 RSS。tcpdump 則記錄程序 RSS。
- SBI 在 `br-qkd-perf` 擷取 9 NF 彼此之間的 IPv4 TCP；KME 位址不在這個網路的 NF 對應內。
- KM 在 QKDN bridge 另錄 NF ↔ KME，輸出 `km-bytes.csv` 與 `km-capture/sbi.pcap`；排除 KME ↔ KME。
- 主要 bytes 為 IPv4 total length，包含握手、ACK、重傳與 IP/TCP 開銷；輔助為 TCP payload。
  不是 HTTP/2 應用 bytes。重傳分類未實作，CSV 留空表示未知。
- 每筆封包以來源端計入全網一次；各 NF TX／RX 為不同檢視，不相加當全網總量。
- 保留完整原始 pcap。post-check 的 CSV／summary／resources 對應 `[t0,end)`；完整監測匯出保留
  `*-full.csv`／`sbi-summary-full.json`，以及 metadata 的監測起訖。KM 完整匯出亦保留在 km-capture。
- 停止後 `capture_ready=false` 表示目前未擷取；`capture_was_ready=true`、ready_utc、stop_requested_utc
  與最終 tcpdump statistics 共同證明該次涵蓋期間，不以停止後的布林值否定已完成的擷取。
- `tls_handshakes` 與 QKD 取用／預取／失敗皆由窗口內 client 日誌計數。
  pool 為每個本地節點 8 個 peer 的 stored_key_count 加總；持續產鑰，不能只用 pool 差值推算取鑰。

`amf_registered_ues` 為相容 v1 保留的 gNB-UE context proxy；另附 definition、amf_gnb_ues、
amf_cached_ues。正常 switch-off 後可能保留 AMF UE cache，不能稱為仍有該數量的已註冊 UE。
活動 RAN context、AMF Session、SMF Session、UPF Session 各自驗證歸零。

## 限制與安全

受限 SSH 不提供 shell、任意路徑或 Docker 命令。logs 使用獨立鎖，prepare 時仍可讀；
只允許文件列出的 21 個來源，不含 MongoDB；最多 5000 行／2 MiB／一小時窗口。
PEM body、SSLKEYLOG 與完整原始 QKD key 遮蔽；fingerprint／key_ID 可保留。

已在本機驗收發現：從 Snap IDE 啟動的程序繼承 `snap.code.code` AppArmor 標籤，tcpdump
拒收其 SIGINT，會造成不完整收尾。未放寬 AppArmor；本機完整驗收改由 systemd 服務啟動。
正常受限 SSH 由 sshd 啟動；VM B 驗收仍應確認該路徑的 post-check 與 0 丟包。
第一筆失敗本機診斷保留為 `local-gate12-classical-20261126203748`，不可當成功結果。

## 安裝與還原

管理員使用 `scripts/install-vma-latency-gate12.py`，必須明確指定來源 checkout、建置 image manifest
與完整 build commit；gate 原始碼必須已提交且乾淨。安裝在新舊 action lock 與 install lock 內重新檢查
無活動場次，凍結 root runtime，驗證候選 status 與既有 SSH launcher，再切換 helper。
憑證只複製必要本機 runtime 檔案，不加入 Git，亦不複製離線 CA 私鑰。

還原 gate helper：

```bash
sudo python3 scripts/install-vma-latency-gate12.py --rollback
```

只能在場次已 post-check／abort 後執行。備份位於 `/opt/vma-latency-gate12/backup-1.1.1/`。
此命令只還原原 helper，不重建舊核心、不切換 volume、不刪除任何證據。
舊核心與新核心共用對外埠，不能在新核心執行時呼叫舊 gate 的 prepare。

VMware 客體的 sleep inhibitor 無法阻止實體主機休眠或斷電；正式矩陣前仍需確認主機穩定。

## 1.2.1 grant expiry acceptance (2026-11-27)

NF/bundle build 891d36c; installed gate source 16b7baf. Operator config SHA-256 `368b5fd41f70ae9af1b60e6f1c616a07666a7b67a5f3b4ef7a7a15c5453ffb65`; TTL3600/window300, min_remaining5/assumed25, max connection age60. Root manifest validates assigned config and bundle source hashes and reports provenance through status/prepare. HTTP failures, expiring discards, expiry source and KME error reasons are recorded without key material.

Local qkd and pqc-qkd ten-UE diagnostics each passed300 sessions over300s, with104/95 successful handshakes and zero dec_keys failures, fallback or packet drops. Isolated30s grant/60s reconnect test passed180 sessions and211 expiry discards. Old pools and PKI were retained. Detailed evidence is outside Git at `/home/andy/Documents/qkd-expiry-validation-20261127/`. VM B four-profile trials are still required before a new formal plan. Earlier local timeout/teardown failures are retained and their cause is unconfirmed; the original collector remains deployed.

## QKDN refresh horizon deployment (2026-11-27)

The isolated expiry branch merges upstream `5f624e1` at `f7591e4`. NF image pins/build remain `891d36c`; no NF image rebuild. New root-owned QKDN bundles are staged at `/opt/qkd-perf-generation-20261127`, preserving persistent volumes and original PKI mounts. Operator config SHA-256 is `5c9a4358e4524752d1caf4d150ff99dd576119614197ea3100ce23b9e238978e`. Manager settings were observed as refresh_ahead900 / refresh_horizon1200. Gate remains1.2.1, with refreshed frozen QKDN provenance; optional generation-policy/per-link admission fields from §9.1 are not implemented.

After all36 links filled, a classical idle core made no enc_keys calls for3600.97s. All61 samples of72 endpoints had positive deliverable_bits (horizon300); minimum25600 bits. Pool sampling uses existing authenticated RPC, not direct live SQLite reads. QKDN expiry/generation/delivery39 tests and gate43 tests passed.

The qkd diagnostic passed300 sessions,100 psk_ke handshakes and zero key failures/capture drops. The first mixed diagnostic failed in round24: IMSI ...899 AMF→UDM smf-select-data GET timed out;239 sessions established,230 released,9 remained. No QKD/KME failures were found. Evidence was retained; a core rebuild cleared runtime state without resetting MongoDB or QKDN volumes. A single same-settings mixed repeat passed300 sessions and97 psk_dhe_ke handshakes, with zero key failures/capture drops. This repeat does not erase the first failure or establish its cause.

Final full manager status RPC repeatedly returned connection closed, while gate Docker health/provenance checks and pool RPCs succeeded. The observed900/1200 settings are from the saved filled-pool status, not a fabricated final snapshot. No protocol limit or NF code was changed. Final core sessions are zero, with no local UE/gNB running. Formal readiness remains false pending VM B investigation and fresh trials; old plan def7eb85c3ee remains separate. Full local evidence and handoff: `/home/andy/Documents/qkd-generation-validation-20261127/`.

## Manager RPC response bound fix (2026-11-27)

Upstream4d13cf4 merged at06375c4. Only the manager package was replaced/restarted; the9 node container IDs/StartedAt and loadedf7591e4 packages remained unchanged, as did NF images/build891d36c. The deployment manifest records component_build_commits and exact per-file hashes; its top build_commit identifies the manager release. Existing root bundle directory, state volume and PKI mounts are preserved. Gate1.2.1 code/SSH policy unchanged; frozen QKDN provenance refreshed. Operator config SHA remains5c9a4358e4524752d1caf4d150ff99dd576119614197ea3100ce23b9e238978e.

With all9 telemetry histories saturated at120 samples, full status JSON was117950 bytes before a local10UE60s functional check and118593 after; equivalent compact RPC envelopes118011/118654 bytes, plus4-byte length header, below unchanged MAX_FRAME262144. All60 sessions paired/zeroed. The old manager-filled.json is24836 bytes and contains only generation, so it cannot measure the historical full RPC reply. New RPC-bound tests2 and gate regression43 pass. A legacy test_transport.py collection attempt lacked the unrelated qkdn_simulator module; no whole-transport-suite claim is made.

Six-part SBI evidence is in `/home/andy/Documents/qkd-rpc-validation-20261127/`. Key distinctions: failure callbacks -3=OGS_TIMEUP, nodeE dec_keys not called in the immediate window, recent AMF/UDM handshakes at19:39:05, residual sessions belong to successful peers891–898/900 after harness docker-stop cleanup. Historical host steal, full post-timeout30s and per-URI UDM/UDR timings were not recorded; none are reconstructed or assumed zero. No four-profile trials/formal plan until VM B reviews the evidence. Safe allowlisted archive and per-file hashes are provided outside Git; private keys/config/pcaps are excluded.
