# VM A gate 1.2 規格：四組 TLS 比較（classical／pqc／qkd／pqc-qkd）

本文件是 `docs/VMA-GATE-INTERFACE.md`（v1）的增補。v1 的金鑰、`restrict`／`command=` 授權、呼叫格式、
參數驗證、exit code、檔案鎖與 4 個動作（`status`／`prepare`／`post-check`／`abort`）**全部不變**；
1.2 擴充 profile 值與回傳欄位，並新增 1 個唯讀動作 `logs`（第 5 節）。VM A 端由 VM A agent 實作與測試，VM B 不代為修改 VM A。

VM B 對應的檢查在 `scripts/latency/vma.py`（`tls_evidence_problems`、`prepare`、`post_check_flags`），
測試用的假 gate 為 `tests/latency/fake_gate.py`（`FAKE_GATE_VERSION=1.2.0`），欄位以兩者為準。

## 1. 版本與部署

- `status.gate_version` 回 `1.2.x`。VM B 只在 ≥ 1.2 時送出 `qkd`／`pqc-qkd`，並要求本文件的新欄位。
- 1.2 只操作新部署（`qkd-perf-*` 容器、`qkd-perf-sbi` 網路、`qkd-perf-db` 與 `qkd-perf-qkdn`），
  四組都由 `feat/qkd-performance` 同一次建置的映像啟動。**舊部署不由 1.2 啟動或刪除**；
  新舊共用 38412/sctp、2152/udp，同時間只能有一套核心在跑。
- `status` 增加：
  ```json
  {"deployment":"qkd-perf","git_commit":"<實際建置 commit，完整 40 碼>",
   "images":{"nrf":"sha256:...", "...":"..."},
   "conn_max_age_s":0,"current_profile":"classical|pqc|qkd|pqc-qkd|null","core_up":true}
  ```
  `git_commit` 必須是建置映像所用的 commit（目前 b1dae1b8…），不再是 gate 部署時的固定值。

## 2. 參數

- `profile` = `^(classical|pqc|qkd|pqc-qkd)$`。其他正規式不變。

## 3. `prepare <profile> <run_id>`

步驟同 v1（保存上一場 → 確認歸零 → 以指定 profile 重建核心 → 驗證 → 基準 → 開始監測），另加：

1. 每個 SBI NF 的 `OGS_TLS_PROFILE` = 要求的 profile；四組的 `OPEN5GS_SBI_CONN_MAX_AGE_S` 相同（gate 設定檔的單一值），
   `OPEN5GS_QKDN_FRESH_PER_REQUEST` 必須為 0（未設定或 0）。
   **正式矩陣使用 60 秒**（使用者 2026-11-26 決定，四組相同）；VM B 的計畫檔固定 `conn_max_age_s: 60`，
   `conn_policy.max_age_s` 不符時 VM B 視為 prepare 失敗。
2. **啟動政策四組一致**：同一份 warmup 設定（例如 NRF 0 s、其他 NF 10 s），不論是否 QKD 組；回傳於 `startup_policy`。
3. qkd／pqc-qkd：重建前確認 manager 與 9 個 KME 為 healthy，並記錄各 KME 可用金鑰量。
   classical／pqc 的 QKDN 是否保持運作，請 VM A 決定並固定一種做法，寫在 `qkdn.running`；
   **建議四組都保持 QKDN 運作**，讓背景 CPU 負載一致。
4. 驗證以實際握手日誌 `[SBI-TLS] Handshake completed: …` 為準（不是設定檔）。

回傳新增／修改的欄位：
```json
{"tls_evidence":{"protocol":"TLSv1.3","group":"x25519 | X25519MLKEM768 | none",
                 "signature":"rsa_pss_rsae_sha256 | mldsa65 | none",
                 "verification":"OK | psk","cipher":"TLS_AES_256_GCM_SHA384",
                 "psk":"no | yes","kex":"dhe | psk_ke | psk_dhe_ke","summary":"<原始一行日誌>"},
 "conn_policy":{"max_age_s":0,"fresh_per_request":false},
 "startup_policy":{"nrf_warmup_s":0,"nf_warmup_s":10},
 "qkdn":{"running":true,"healthy":true,"kme_pool":{"a":1234,"...":"..."}}}
```

各組預期（VM B 不分大小寫、忽略非英數字比對）：

| profile | group | signature | verification | psk | kex |
|---|---|---|---|---|---|
| classical | X25519 | RSA-PSS | OK | no | dhe |
| pqc | X25519MLKEM768 | ML-DSA-65 | OK | no | dhe |
| qkd | none | none | psk | yes | psk_ke |
| pqc-qkd | X25519MLKEM768 | none | psk | yes | psk_dhe_ke |

四組 cipher 都必須是 `TLS_AES_256_GCM_SHA384`。PSK 握手沒有憑證，`signature` 填 `none`、`verification` 填 `psk`。
qkd／pqc-qkd 的 `qkdn.healthy` 不是 true 時，VM B 視為 prepare 失敗。

## 4. `post-check <run_id> <t0_utc> <end_utc> <expected_sessions>`

v1 欄位（sessions、counters_after、SBI 擷取欄位等）不變，另加下列欄位。統計窗口為 `[t0_utc, end_utc)`。

### 4.1 `tls_handshakes`（四組都要）
來源：9 個 SBI NF 在窗口內的 `[SBI-TLS] Handshake completed` 日誌（client 端，每條新連線一筆）。
```json
"tls_handshakes":{"total":11,"by_kex":{"dhe":11},"psk_yes":0,"psk_no":11,
                  "other_cipher":0,"failed":0,"by_nf":{"amf":4,"...":"..."}}
```
- `by_kex`：依日誌 `KEX=` 分組計數，鍵為 `dhe`／`psk_ke`／`psk_dhe_ke`（出現其他值時照原字串列出）。
- `other_cipher`：cipher 不是 TLS_AES_256_GCM_SHA384 的握手數。
- `failed`：窗口內 `SBI TLS handshake failed` 的次數。
- 上述每個值都必須是整數；無法統計時回 `null` 並在 `warnings` 說明（VM B 會標記，不會猜）。

### 4.2 `qkd`（qkd／pqc-qkd 必填，classical／pqc 填 `null`）
```json
"qkd":{"keys_consumed":11,"prefetched":13,"key_request_failures":0,"no_prefetched_key":0,
       "certificate_refused":0,"fallback_handshakes":0,
       "kme_pool_before":{"a":1234},"kme_pool_after":{"a":1210}}
```
| 欄位 | 日誌來源（窗口內計數） |
|---|---|
| `keys_consumed` | `[QKDN-PSK] SBI client connection key identity fingerprint=` |
| `prefetched` | `[QKDN-PSK] SBI client prefetched key identity fingerprint=` |
| `key_request_failures` | `QKDN key request failed`（client 與 server 端都算） |
| `no_prefetched_key` | `No prefetched QKD key` |
| `certificate_refused` | `Certificate handshake refused for QKD SBI peer` |
| `fallback_handshakes` | `PSK=no` 的成功握手數（QKD 組應為 0） |

### 4.3 QKDN 資源與 KM 流量（qkd／pqc-qkd 必填；classical／pqc 有 QKDN 在跑時也請提供）
- `qkdn_resources_file`：manager 與 9 個 KME 的 CPU／記憶體，格式同 `resources.csv`，`entity=qkdn-<name>`。
  **不併入** 9 個 SBI NF 的 CPU 合計。
- `km_traffic_file`：NF ↔ KME 的 bytes（每秒、分 NF 與 KME），與 `sbi-bytes.csv` 分開。
- `sbi-bytes.csv`／`sbi.pcap` 必須只含 9 個 SBI NF 之間的流量；請確認 KME 的位址不在 SBI 擷取的過濾條件內，並在 `sbi-summary.json` 記錄所用的過濾條件。

### 4.4 VM B 的處理（照實標記，不停止）
VM B 不因下列情況停止矩陣，而是寫入該場 `vma.json` 的 `flags`，由分析決定是否排除：
`tls_handshakes_missing`、`tls_kex_mismatch`、`tls_cipher_mismatch`、`tls_handshake_failures`、
`unexpected_psk`（classical／pqc 出現 PSK 握手）、`qkd_fallback`、`qkd_key_failures`、
`qkd_key_count_mismatch`（`keys_consumed` ≠ 該組 KEX 的握手數）、`qkd_evidence_missing`、`qkdn_files_missing`。
有 `qkd_fallback` 的場次不與正常 QKD 場次合併。

## 5. `logs <source> <since_utc> <until_utc>`（唯讀，新增）

讓 VM B 直接讀取 VM A 的容器日誌做診斷，取代人工轉貼。**不改變任何狀態**。
- `source` = `^(nrf|amf|smf|ausf|udm|udr|pcf|nssf|bsf|upf|qkdn-manager|qkdn-node-[a-i]|gate)$`，
  對應新部署的 `qkd-perf-<nf>`、`qkd-perf-qkdn-*` 容器，`gate` = gate 自己的日誌。
  不接受路徑、容器 ID、萬用字元或其他名稱；MongoDB 不開放。
- `since_utc`／`until_utc` 用 v1 的 UTC 正規式；`0 < until − since ≤ 3600 s`，否則 exit 2。
- 實作只能是固定的 `docker logs --timestamps --since <since> --until <until> <固定容器名>`
  （或讀 gate 自己的日誌檔），不得把參數交給 shell。
- 上限 5000 行或 2 MiB（取先到者，保留最舊的部分並設 `truncated:true`）。
- **遮蔽**：含 `PRIVATE KEY`、`CLIENT_RANDOM`／`*_TRAFFIC_SECRET`（SSLKEYLOG 格式）或完整 QKD 金鑰值的行，
  以 `[redacted]` 取代並計入 `redacted`；只保留金鑰 fingerprint／key_ID。
- 不取檔案鎖：`prepare`／`post-check` 執行中也可呼叫（busy 時仍回傳），但同時間只允許一個 `logs`。
- 回傳：
  ```json
  {"ok":true,"verb":"logs","source":"amf","window":["...Z","...Z"],
   "lines":["2026-11-26T08:54:03.123456Z <原始一行>", "..."],
   "line_count":123,"truncated":false,"redacted":0}
  ```
- 每次呼叫記錄在 gate 日誌（呼叫時間、source、窗口、行數）。

## 6. 訂閱資料

`scripts/provision-test-subscribers.py` 目前寫死 DB 容器 `db`，並假設前 10 筆已存在。
1.2 部署請以參數或環境變數指定 DB 容器（`qkd-perf-db`），並能從空 DB 建立 100 筆
（001011234567891～001011234567990）。改這支腳本時請另開 commit，不要改動已凍結的分支。
`prepare` 的 `subscribers.count` 照 v1 回報。

## 7. 驗收

1. VM A 本機自測：四組各一次 prepare → 10 UE（VM A 本機診斷）→ post-check，核對第 3、4 節所有欄位；
   刻意暫停一個 KME 的 qkd 場次，`post-check` 應出現 `key_request_failures` > 0 且 `fallback_handshakes` = 0。
   `logs`：每個 source 各一次；錯誤 source（如 `db`、`../x`、`amf;id`）與超過 3600 s 的窗口回 exit 2；
   放一行假的 `CLIENT_RANDOM …` 確認被遮蔽。
2. VM B：`status` 回 1.2、非介面指令仍回 exit 2；跨 VM 單 UE 與 10 UE 接入已通過後，
   每組 1 場 10 UE、60 s 的全自動試跑，人工核對。
3. 通過後才產生正式計畫：`--profiles classical,pqc,qkd,pqc-qkd --conn-max-age-s <值>`，
   每個 (N, rep) 以 Williams 拉丁方輪替四組，共 11 × 3 × 4 = 132 場；`--conn-max-age-s 60`。

## 8. 不在 1.2 範圍

- 不開放 shell、任意指令或轉送；除 `logs` 外不新增 verb，`logs` 不能寫入或重啟任何東西。
- 不在 gate 內切換連線存活上限：一份正式矩陣只用一個值，變更須改 VM A 設定並由 `status`／`prepare` 回報。

## 9. 增補（2026-11-26 HTTP 400 事件後，與 NF／QKDN 修正一起部署）

向下相容的新增欄位；版本號由 VM A 決定（建議 `1.2.1`）。VM B 不因欄位缺少而停止，但正式計畫只在欄位齊全時產生。

- `status`／`prepare` 增加 QKDN 版本與政策來源：
  ```json
  "qkdn":{"running":true,"healthy":true,"kme_pool":{"a":...},
          "build_commit":"<建置 QKDN bundle 的 commit>","config_sha256":"<deployment.json 或 open5gs_all_nf.json 的 sha256>",
          "km_policy":{"key_ttl_seconds":3600,"delivery_window_seconds":300}},
  "nf_qkd_policy":{"min_remaining_s":5,"assumed_lifetime_s":25}
  ```
  `nf_qkd_policy` 取自 NF 環境變數 `OPEN5GS_QKDN_KEY_MIN_REMAINING_S`／`OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S`（未設定即預設值）。
  `kme_pool` 改由 `delivery_window_seconds` 門檻計算，數值會比先前略低。
- `post-check` 的 `qkd` 增加（窗口內計數）：
  | 欄位 | 來源 |
  |---|---|
  | `keys_discarded` | NF 日誌 `[QKDN-PSK] SBI client discarded expiring prefetched key` |
  | `kme_failures_by_reason` | KME audit 行（`"event":"etsi014"`、`status`≠200），依 `operation` 與 `reason` 分組，例如 `{"dec_keys/expired":0}` |
  | `expiry_source` | NF `prefetched key` 行的 `expiry=kme|assumed` 計數，正式場次應全為 `kme` |
- `key_request_failures` 依 VM A 的修正（`fix/gate12-qkd-http-failure-counts` 0ed3e6f）同時計入 HTTP 非 200 與無效 200 回應。
- `logs qkdn-manager`／`logs qkdn-node-[a-i]` 應能讀到第 3.2 節（`docs/QKD-PERFORMANCE-INTEGRATION.md`）的 JSON 行；
  遮蔽規則不變（KME 行本身不含金鑰值）。

### 9.1 增補（2026-11-27 試跑 HTTP 503 中斷後）

- `status`／`prepare` 的 `qkdn` 增加產生器政策（取自 QKDN 設定的 `generation`）：
  ```json
  "generation_policy":{"target_bits":32768,"resume_bits":24576,"refresh_ahead_seconds":900,"refresh_horizon_seconds":1200}
  ```
- 建議同時回報各節點的最小鏈路可發送數 `kme_pool_min_link`（`/status` 各 peer `stored_key_count` 的最小值），
  正式矩陣的 pre-check 若任一節點為 0 應拒絕開始（以 `qkdn_pool_empty` 失敗，不重試）。
- `enc_keys/insufficient_local_keys` 計入 `kme_failures_by_reason`（已實作）；VM B 經 `key_request_failures` 標為 `qkd_key_failures`。

## 10. gate 1.3：CPU 隔離與 QKDN 就緒（2026-11-29，正式量測前必須部署）

背景見 `docs/QKD-PERFORMANCE-INTEGRATION.md` §3.1.4。VM A 為 6 vCPU。QKDN 的 BB84 模擬在補鑰時可吃滿 3～5 核；
與 NF 共用 CPU 時，取鑰延遲曾達 35 s，NF 取鑰逾時為 3 s。VM B 只在 `gate_version` ≥ 1.3 時送出含 `resource_policy` 的計畫。

### 10.1 部署
- 四組 profile 的核心 compose（`runtime/deployment/<profile>.json`）裡，db 和 10 個 NF 都要直接寫 `cpuset: "0-2"`。
  不要另外用 override 檔，`prepare` 重建後 cpuset 必須保留。改完後重新記錄每個 compose 的 SHA。
- QKDN manager 和 node-a～i 寫 `cpuset: "3-5"`。
- **四組都讓 QKDN 持續運作**，矩陣中不啟動、也不停止 QKDN。
  - Williams 順序每場都會換 profile，每次重新補鑰要 10～15 分鐘，無法做到。
  - 這樣四組的背景負載一致，`qkdn.running` 一律回報 `true`。
- QKDN 程式和設定不變（telemetry、poll、target_bits 都不改）。

### 10.2 `prepare` 新增
- `resource_policy.containers`：用 `docker inspect` 讀出 21 個容器實際的 `HostConfig.CpusetCpus`。
  核心容器名稱用 db、nrf…upf，QKDN 用 `qkdn-manager`、`qkdn-node-a`～`i`。
  ```json
  "resource_policy":{"containers":{"db":"0-2","amf":"0-2","...":"0-2","qkdn-manager":"3-5","qkdn-node-a":"3-5","...":"3-5"}}
  ```
- `qkdn.running`：四組都要是 `true`。
- `qkdn.ready`（只有 qkd、pqc-qkd 需要；classical、pqc 回 `null`）：
  - 核心重建完成後，每 15 s 讀一次 manager status，直到同時滿足以下兩項：
    - 9 個節點的 telemetry 都是 `online`，不是只看容器在跑；
    - 36 條鏈路兩端共 72 個 KMA `available` 的最小值 ≥ `threshold_bits`（16384，即 target_bits 的 50%）。
  - 最多等 900 s，超過就以 `qkdn_not_ready` 失敗，不重試。
  ```json
  "qkdn":{"running":true,"healthy":true,"ready":{"nodes_online":9,"min_link_available_bits":27904,
          "threshold_bits":16384,"waited_s":12,"checked_utc":"...Z"}}
  ```
- VM B 會比對計畫的 `resource_policy`。任何容器的 cpuset 不符、QKDN 沒在跑，或 QKD 組的金鑰池未就緒，都視為 prepare 失敗。
  失敗後 VM B 會送 `abort`，然後停止矩陣。

### 10.3 `post-check` 新增（窗口 `[t0, end)`）
```json
"resource_policy":{"containers":{"...":"0-2"},"cpuset_changed":false},
"qkdn_health":{"samples":5,"not_online_samples":0},
"sbi_events":{"slow_responses":0,"buffered_input_releases":0,"connection_timer_expired":0,
              "smf_unhandled_sbi_events":0,"slow_by_pair":{"amf->smf":0}},
"qkd":{"...":"...","kme_latency_ms":{"n":40,"p50":105.2,"p99":2854.6,"max":2854.6}}
```
| 欄位 | 來源 |
|---|---|
| `resource_policy.cpuset_changed` | post-check 時再 inspect 一次。21 個容器的 ID、StartedAt、cpuset 與 prepare 時相同就填 `false`，不同填 `true`，無法判斷填 `null` |
| `qkdn_health` | 窗口內每 60 s 的 manager status；只要有任一節點不是 online，該筆樣本就算一次 `not_online_samples` |
| `sbi_events.slow_responses` | 9 個 NF 日誌中 `SBI slow response` 的行數；`slow_by_pair` 依「來源→目標」分組計數 |
| `sbi_events.buffered_input_releases` | `SBI buffered TLS input without socket event` 的行數 |
| `sbi_events.connection_timer_expired` | `Connection timer expired` 的行數 |
| `sbi_events.smf_unhandled_sbi_events` | SMF 日誌 `No handler for event OGS_EVENT_NAME_SBI_SERVER` 的行數（session 卡在 wait_5gc_sm_policy_association） |
| `qkd.kme_latency_ms` | 窗口內 KME audit 行（enc_keys + dec_keys）的處理時間分佈，用 nearest-rank 計算 |

VM B 照實標記這些情況，不會因此停止矩陣：`cpuset_changed`／`cpuset_unverified`、`qkdn_degraded`、`qkdn_health_missing`、
`sbi_slow_responses`、`sbi_timeouts`、`smf_stuck_context`、`sbi_events_missing`、`kme_slow`（max ≥ 3000 ms）、`kme_latency_missing`。
session 沒有歸零的話，post-check 本來就會失敗（`counters_after.zero`），矩陣會停下。

### 10.4 驗收
1. VM A 自測：
   - 四組各跑一次 prepare → post-check（不接 UE 也可以），逐一確認 21 個 cpuset 值。
   - pqc-qkd 的 prepare 要回報 `qkdn.ready`。
   - 刻意把一個 NF 的 cpuset 改成 0-5，下一次 prepare 應該恢復成 0-2（因為設定寫在 compose 裡）。
2. VM B：用 `--core-cpuset 0-2 --qkdn-cpuset 3-5` 產生試跑計畫，四組各跑 1 場 10 UE、60 s，人工核對結果。
