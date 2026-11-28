# 四組 TLS 比較的整合說明（classical／pqc／qkd／pqc-qkd）

分支 `feat/qkd-performance`：由 `feature/qkdn-nf-test`（a997782）開出，合併 `feat/tls-performance-baseline`（063f402）。
`feat/tls-performance-baseline` 凍結，對應已完成的 classical／PQC 兩個系列，不再修改。

## 1. 四組的定義

由每個 SBI NF 的 `OGS_TLS_PROFILE` 選擇（`lib/sbi/tls-profile.h`）；無效或空值會拒絕，不會退回其他組。

| 組別 | 金鑰交換（TLS 1.3 模式） | SBI 握手的身分驗證 | 對稱加密 | 前向保密 |
|---|---|---|---|---|
| classical | X25519（(EC)DHE） | RSA-PSS 憑證 | TLS_AES_256_GCM_SHA384 | 有 |
| pqc | X25519MLKEM768（(EC)DHE／KEM） | ML-DSA-65 憑證 | TLS_AES_256_GCM_SHA384 | 有 |
| qkd | 只有 QKDN PSK（psk_ke，無 (EC)DHE） | QKDN PSK（無憑證） | TLS_AES_256_GCM_SHA384 | 無 |
| pqc-qkd | QKDN PSK + X25519MLKEM768（psk_dhe_ke） | QKDN PSK（無憑證） | TLS_AES_256_GCM_SHA384 | 有 |

- psk_ke：連線金鑰只由 QKDN PSK 推導，握手沒有任何非對稱運算；該 QKD 金鑰日後外洩即可解密該連線。
  實作：client 設 `SSL_OP_ALLOW_NO_DHE_KEX`（提出 psk_ke），server 設 `SSL_OP_ALLOW_NO_DHE_KEX | SSL_OP_PREFER_NO_DHE_KEX`
  （選 psk_ke；需 OpenSSL ≥ 3.3，否則 qkd 組的 server 啟動失敗）。ClientHello 仍帶 X25519 key_share（未被使用）。
- psk_dhe_ke：連線金鑰由 QKDN PSK 與 X25519MLKEM768 結果共同推導，須同時破解兩者。

- qkd 設定的 ECDSA P-256、pqc-qkd 設定的 ML-DSA-65 憑證只用在非 PSK 路徑（例如 NF 向 KME 的 HTTPS）；SBI PSK 握手不帶憑證。
  外部 PSK 與憑證同時驗證需要 RFC 9973，OpenSSL 不支援（見 `qkdn/docs/open5gs_qkd_sbi_psk_design.md`）。
- 未設定 `OGS_TLS_PROFILE` 時沿用 QKDN 分支原本的 `OPEN5GS_TLS_GROUP`／`OPEN5GS_TLS_SIGALGS`。
- 明確設為 classical／pqc 時，即使環境中有 QKDN 變數也不啟用 PSK（client 與 server 都是）。
- 設為 qkd／pqc-qkd 但缺 `OPEN5GS_QKDN_KEYS_URL`／`OPEN5GS_QKDN_PEER_MAP`，NF 啟動即失敗。
- 四組使用同一份 `Dockerfile.base` 建置（`-DOPEN5GS_QKDN_SBI`）；`*-qkdn-only` 與 `*-pqc-mldsa-hardened` 只是同一份程式的不同 tag。
  正式量測請以同一次建置的映像跑四組，記錄 image ID。

## 2. 連線政策（四組相同）

| 變數 | 預設 | 作用 |
|---|---|---|
| `OPEN5GS_SBI_CONN_MAX_AGE_S` | 0（不限） | 連線建立超過 N 秒後不再被新請求沿用，改建新連線（`CURLOPT_MAXLIFETIME_CONN`）。四組設相同值。 |
| `OPEN5GS_QKDN_FRESH_PER_REQUEST` | 0 | 1 = QKDN 分支原本的行為：每個 SBI 請求新連線、新金鑰（僅 qkd 組有意義）。 |

- 所有 HTTPS 請求都設 `CURLOPT_PIPEWAIT=1`：連線建立中時等待多工，不另開平行連線（四組相同）。
- 請求次數門檻（例如每 1000 個請求重建）libcurl 沒有對應選項，目前只實作時間門檻。
- 啟動日誌：`[SBI-TLS] Client connection max age: N s`、`[QKDN-PSK] SBI client QKDN PSK enabled, mode=connection-reuse|fresh-connection-per-request`。

## 3. QKD 金鑰的取得（connection-reuse 模式，預設）

- 每個目標 NF（client）在背景預取 2 把金鑰（`enc_keys`）。只有 libcurl 真正建立新 TLS 連線時才取用一把，取用後立刻背景補一把。
- 沿用既有連線的請求不碰 KME、不等金鑰。只有某目標當下沒有預取金鑰時（第一次連線、或剛用完）請求才等待補充完成。
- Server 端不變：握手時以 key_ID 向自己的 KME `dec_keys`（背景執行緒）。
- 金鑰在握手完成後清除；不使用 TLS session resumption（每條新連線都用新的 QKD 金鑰）。

### 3.1 金鑰有效期（2026-11-26 正式矩陣 HTTP 400 事件後的修正）

事件：KME 的 `enc_keys` 依建立時間挑最舊的可用材料，原本只要求剩餘約 31 秒（`delivery_window` = min(30, TTL/3)），
grant 繼承材料的 expires 減 1 秒，所以新發的 grant 常只剩約 30 秒。NF 預取 slot 沒有記錄期限、且以 LIFO 取用，
60 秒重連時會把已過期的 key_ID 放進 ClientHello，收端 `dec_keys` 回 HTTP 400，握手失敗（第 4、8、15 場）。

修正（三處都要，單獨調任何一項都不足以保證）：

| 位置 | 修正 |
|---|---|
| KME `enc_keys`／`dec_keys` | 每把金鑰回傳 `key_ID_extension.expires`（grant 的 UNIX 到期時間，兩端相同）。HTTP 回應的錯誤內容不變。 |
| KM 政策 | 新增選用的 `km.delivery_window_seconds`（未設定時維持 min(30, TTL/3)）。`open5gs_all_nf.json` 設為 **300**：發出的 grant 至少還有 5 分鐘，遠大於 60 秒的連線存活上限。`/status` 的 `stored_key_count` 用同一門檻計算。 |
| NF 預取 slot（`lib/sbi/qkd-slot.h`） | 每把金鑰記錄 grant 到期時間；依到期時間由早到晚排序（同時到期者先進先出），取用一律取最早到期且仍可用者。剩餘不足 `OPEN5GS_QKDN_KEY_MIN_REMAINING_S`（預設 5 s）的金鑰在請求入口、補鑰完成與 TLS callback 三處被清除（記錄 `discarded expiring prefetched key`），並非同步補鑰；沒有可用金鑰時請求等待補鑰，TLS callback 不阻塞。 |

- KME 未回報期限（舊版 KME 或 AMF 舊 pilot provider）時，NF 假設 `OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S`（預設 25 s，低於 KME 最短約 30 s），
  只記一次警告，仍不會使用過期金鑰。超過 1 天的期限值視為不可信，同樣改用假設值。
- fail-closed 不變：沒有可用金鑰就拒絕該握手，不回退憑證；過期檢查不停用；delivered 的金鑰不重用。
- NF 日誌（新增欄位附在 fingerprint 之後，既有計數字串不變）：
  ```
  [QKDN-PSK] Prefetched key policy: min_remaining_s=5.0 assumed_lifetime_s=25.0 order=earliest-expiry-first
  [QKDN-PSK] SBI client prefetched key identity fingerprint=<24 hex> remaining_s=<s> expiry=kme|assumed
  [QKDN-PSK] SBI client connection key identity fingerprint=<24 hex> remaining_s=<s>
  [QKDN-PSK] SBI client discarded expiring prefetched key fingerprint=<24 hex> remaining_s=<s> peer=<fqdn>
  ```

### 3.1.1 產生器的補鑰門檻（2026-11-27 試跑中斷後的修正）

事件：試跑 trial-expiryfix（VM B 2026-11-26T18:07Z，pqc-qkd）10 UE 全部註冊逾時，NF 日誌為 `QKDN key request returned HTTP 503`，
post-check `kme_failures_by_reason` = `enc_keys/insufficient_local_keys` 88 次，淘汰 0、`dec_keys` 失敗 0（過期修正本身有效）。
前兩場 classical／pqc 不取鑰，但各節點 `kme_pool`（已排除最後 300 s）在約 4 分鐘內由約 600 降到 35～180。

原因：產生器（`manager/generation.py`）以 `available_bits` 判斷是否補鑰，它包含已進入發送門檻（最後 `delivery_window_seconds`）、
`enc_keys` 不再發出的材料。每條鏈路補到 `target_bits`（128 把）就停；沒有消耗時這一批會一起老化，一起進入最後 300 s，
這段時間產生器認為池是滿的，KME 卻無鑰可發，最長約 300 s 中斷（大約每小時一次，時間點取決於該批產生時刻）。
舊設定（門檻約 30 s）有同樣缺陷，只是中斷較短；第 3.1 節把門檻改成 300 s 後才變得明顯。

修正：
- `pool_status` 接受 `horizon_seconds`，回傳 `deliverable_bits`（剩餘 > horizon 的 available 材料）；產生器以它做 target／resume 判斷。
  容量檢查（`used_bits`）不變。
- 新增 `generation.refresh_ahead_seconds`（預設 0），horizon = 發送門檻 + refresh_ahead，須小於 TTL。
  `open5gs_all_nf.json` 設 **900**：horizon 1200 s，舊批在仍可發送時（還剩 300～1200 s）就開始補新的一批；
  35 條 256 bit／輪的鏈路每輪 1 把、輪距 1 s，此次觀察約 0.3 把／s／鏈路，補滿 128 把約 400～450 s，小於 900 s。
- 代價：閒置時每批材料在約 2400 s 時被新的一批取代，舊批仍會先被用掉（enc_keys 取最舊），沒用到的到 TTL 才過期，只影響材料使用率。

### 3.1.2 manager 完整 status RPC 斷線（2026-11-27 VM A）

現象：UE 測試後 manager `status`（RPC）連續回 `ConnectionError: connection closed`；補滿時（尚無 KME 請求紀錄）可讀。
原因：回應超過 `common/transport.py` 的 `MAX_FRAME`（262144 bytes），`encode()` 拋出 ValueError，伺服端吞掉例外直接關線。
9 節點 × 120 筆 telemetry history 加上每節點最近 40 筆 KME 請求，光 telemetry 就約 275 KB（測試重建）；5f624e1 在 pool 狀態增加的欄位約 3 KB。
修正（不改協定上限）：RPC status 的 telemetry 以 `history_samples` 取代 history（約 95 KB；dashboard 仍經 HTTP 取得完整 history）；
回應過大時改回 `{"ok":false,"error":"response_too_large"}`，不再無聲關線。

### 3.1.3 AMF→UDM GET 逾時（2026-11-26T19:40Z pqc-qkd 診斷；2026-11-27 判定為 libcurl 漏處理緩衝輸入並加補救）

已知（VM A 原始證據）：`Connection timer expired [METHOD:GET]` 19:40:07.147，`nudm-sdm/v2/<supi>/smf-select-data`；
AMF 交易計時器（10 s）在 19:40:06.156 先到期，請求約在 19:39:56.15 送出。UDM 在 19:40:07.148（1 ms 後）記錄 `RST_STREAM received: stream_id=827`。
另一筆相同 URI 的逾時見於 qkd 短 grant 診斷（16:38:19，IMSI…900）。

推論（時間吻合，尚非證明）：RST_STREAM 是 AMF 取消這個 GET，表示請求已經過既有連線送到 UDM，UDM 10 s 內沒有回應。據此排除：
- AMF 端等金鑰：AMF→UDM 連線 19:39:05 建立，送出時約 50 s，未達 60 s 上限，也不需要新金鑰；
- 握手／KME：窗口內沒有 AMF→UDM 新握手，node E 沒有 dec_keys，18 筆 KME audit 最大 215 ms；
- 伺服端 KME 查詢阻塞主迴圈：QKD server 的 `SSL_accept`（含 dec_keys）在 `tls_accept_worker` 執行緒執行，不在 NF 主迴圈。
剩下的可能：UDM→UDR 這段（UDM→UDR 連線同在 19:39:05 建立）、UDR／MongoDB、或 UDM 本身處理。現有 INFO 日誌沒有逐請求的 URI／stream／時間，無法區分。

加入的診斷紀錄（`lib/sbi/client.c`、`lib/sbi/nghttp2-server.c`）：
- 一律開啟、只在錯誤路徑：client 連線計時器到期時多一行
  `Connection timer state: elapsed_ms=… in_multi=… qkd_waiting=… local_port=… new_connections=…`；
  server 串流被重設時 `RST_STREAM stream_id=… peer_port=… responded=<status|0> elapsed_ms=… [GET] <uri>` 與
  `Closed stream … responded=…`。正常請求不多任何日誌。
- `OPEN5GS_SBI_TRACE=1` 才開啟（預設關閉，正式場次不得開啟）：每個請求 client `send`／`done`（status、curl 結果、耗時、local_port、是否新建連線）、
  server `recv`／`resp`（stream、peer_port、耗時）。client `local_port` 與 server `peer_port` 相同即為同一條 TCP 連線。

**2026-11-27 判讀（c77a17f 診斷 + VM B 重現）：AMF 端 libcurl 漏處理已到達的回應。**
VM A 兩組各 1 h 都沒有重現逾時，但 pqc-qkd 有一筆同類 GET 耗時 8975.3 ms，時間線如下：
- 03:08:34.585：AMF 送出請求。
- 34.587：UDM 收到（stream 623、peer_port 52544）。
- 34.590：UDM→UDR 完成（2.8 ms），UDM 準備好 200 回應（2.9 ms）。
- 34.5906：UDM 送出加密資料；AMF 在 .590775 回 ACK。
- 之後這條連線 8.97 s 沒有任何封包。
- 43.560382：下一個封包是 AMF 新送的 DELETE（同一 UDM client）。舊的 GET 在新請求送出的同一毫秒完成，早於 DELETE 回應可能到達的時間。

這段時間 AMF 其他連線有 79 個封包，其他 UE 的流程照常進行，AMF 容器 CPU 約 0%。由此排除 UDM、UDR、MongoDB、網路、QKD 金鑰和 AMF 主迴圈阻塞。

機制（VM B 在 libcurl 8.16.0 與 8.23.0 重現，`tests/sbi-curl-stall/`）：
- libcurl 對 OpenSSL 開了 read-ahead。UDM 每個 HTTP/2 frame 都是一筆獨立的 TLS record，同時到達的多筆回應會一次被讀進 OpenSSL。
- 如果 libcurl 那一輪只跑「自己的回應排在前面」的傳輸，例如由 timer 觸發的一輪，這筆傳輸在自己的 stream 結束後就停止讀取（`h2_progress_ingress`）。
- 因為下層「還有資料」，它也不把別的傳輸標記為 dirty。其他 stream 的 record 就留在 OpenSSL 裡（`SSL_has_pending`=1）。
- socket 已經讀空，epoll 不會再通知，那筆傳輸要等同一連線有新請求才會被處理，否則就逾時。

重現時讓一筆傳輸單獨跑一輪：8.16.0 有 19/20 輪卡住，8.23.0 有 20/20 輪卡住，新請求一到就放行。控制組全部為 0。升級 curl 不能解決這個問題。

修正（`lib/sbi/client.c` 的 `client_run_buffered_input`，四組共用）：
- 每次 `curl_multi_socket_action` 之後，用 `CURLINFO_TLS_SSL_PTR` 檢查這個 client 尚未完成的連線，看 OpenSSL 是否還有緩衝輸入。
- 如果有，對這個 client 的輸入 socket 再跑一次 `CURL_CSELECT_IN`，最多 2 輪。
- libcurl 8.16.0 的 `CURLINFO_ACTIVESOCKET` 會回 `CURL_SOCKET_BAD`，所以改由 `sock_cb` 登記的 socket 清單取得 socket。
- 只剩不完整 record 時，這次額外執行只會讀到 EAGAIN，剩下的資料到達後會照常觸發 socket 事件。
- 重現程式加上同一個補救後，兩個版本都是 0 卡住。

常駐日誌（正式場次也開啟，數量用於每場統計）：
- `SBI buffered TLS input without socket event: re-ran N socket(s), completed M request(s) [count=K]`：補救確實放行了請求。
- `SBI slow response: elapsed_ms=… method=… status=… curl=… local_port=… uri=…`：任何 client 請求耗時 ≥ 1000 ms。

限制：重現用的是人為觸發，AMF 裡是哪個 timer 或事件造成「只跑一筆傳輸」的那一輪，沒有直接證據。2026-11-26 的兩次 10 s 逾時沒有封包層證據，只能說和這個機制相符。

### 3.1.4 VM 資源、QKDN CPU 隔離與 pqc-qkd 長測（2026-11-28～29）

**時序**
- **2026-11-27 第 11 項未通過**：VM A 4 vCPU／12 GB，VM B 4 vCPU／12.6 GB，宿主機 8 實體核心（16 邏輯）／24 GB。
  兩台 VM 的記憶體加總超過實體容量，而且 QKDN 補鑰要 3～5 核，VM A load1 達 70～79。
- **重新配置**：VM A 改成 6 vCPU／16 GB，VM B 改成 2 vCPU／4 GB；量測期間兩台都暫停自動更新（只 stop、不 disable）。
- **classical 10 UE、60 分鐘**，NF 不限核：3600／3600 成功，9 個 NF 的 SBI 警告都是 0。
- **只開 QKDN，不接 UE**：
  - 金鑰池空的時候，QKDN 合計平均 3.39 核、峰值 5.45 核；
  - 補滿後仍約 1.6 核，主要是 telemetry 每 1 s 一次、generation 每 10 s 輪詢一次。
- **classical 10 UE、60 分鐘，cpuset 為 NF 0-3、QKDN 4-5**：3599／3600 成功，SBI 警告是 0。
  跳過的 1 個觸發是 UERANSIM UE 的 RRC 執行緒停頓約 110 ms，UAC 檢查逾時，PDU 請求沒有送出。
  NGAP 封包可以證實這一點。
- **pqc-qkd 10 UE、60 分鐘，同一 cpuset：失敗**。
  - 約 15 分鐘後，金鑰池低於門檻，開始補鑰，QKDN 吃滿 2 核。
  - KME 的 enc_keys 最慢 34.9 s，NF 取鑰的逾時是 3 s。
  - 連帶造成 SMF→PCF 504、AMF 收到 SMF 504，10 個 UE 同時失敗。
  - 約 14 分鐘後補鑰完成才恢復，時間和開機時從空池補滿的時間相同。
  - 另外，SMF 在 `smf_gsm_state_wait_5gc_sm_policy_association` 等待時逾時，session 沒有清理（No handler for event OGS_EVENT_NAME_SBI_SERVER），
    3 個 UE 到結束都無法恢復。這是 Open5GS 上游的行為，未修改，列為已知限制。
- **cpuset 改成 NF 0-2、QKDN 3-5**：用 `docker update` 即時修改，沒有重啟容器。
  - 核心運作但沒有 UE 時，NF 之間的 SBI 連線每 60 s 重建一次，持續消耗金鑰，所以池子不會到 36/36 target_reached。
  - 就緒條件改成：72 個 KMA available 都 ≥ target_bits 的 50%，而且 9 個節點都 online。
- **pqc-qkd 100 UE、300 s**：2942／2942 成功、0 次重試，沒有取鑰失敗或回退，session 歸零。
  - 啟動那一分鐘，446 筆 SBI ≥ 1 s，全部出現在冷連線上：多跳依賴同時建立連線，加上 enc_keys 要 1～2.8 s。
  - 穩定期的中位數 22 ms。QKDN 一直用掉約 2.9 核（3 核）。
  - VM B 只有 2 vCPU，排程 p99 61 ms，沒過門檻；VM B 4 vCPU 時，歷次 100 UE 都在約 22 ms。因此 VM B 改回 4 vCPU。

**正式量測的決定（使用者 2026-11-29）**
- 用 gate 1.3（`docs/VMA-GATE-1.2.md` §10）：
  - 四組的 compose 都直接寫 cpuset，NF+DB 用 0-2、QKDN 用 3-5；
  - QKDN 四組都持續運作；
  - QKD 組每場 prepare 都要等金鑰池就緒；
  - post-check 回報 cpuset 是否改變、QKDN 健康、SBI 事件、KME 延遲分佈。
- **第 11 項驗收標準**：
  - classical 照原標準（SBI ≥ 1 s 為 0）。
  - QKD 組不再要求 60 分鐘長測（長時間一定會碰到補鑰），改成正式條件下的 300 s 場次。條件是：
    - 沒有 SBI 逾時；
    - 沒有取鑰失敗或回退；
    - 沒有卡住的 session。
  - 啟動期間的 SBI ≥ 1 s 只記錄（`sbi_slow_responses`），不算失敗。
- **分析時**：初次註冊（kind=initial）和穩定期的重新註冊（rereg）分開報告；每場都附 KME 延遲分佈。
- **報告須註明**：
  - QKDN 是模擬，跑在 3 個專用 vCPU 上，而且接近飽和，KME 延遲因此被放大，不代表實體 QKD 設備；
  - 兩台 VM 合計 10 vCPU，超過實體 8 核，但在 16 個邏輯處理器以內。

### 3.2 KME／manager 的安全日誌（docker logs 可讀）

KME 每個 ETSI 014 請求輸出一行 JSON 到 stdout（不含金鑰、material、base64、HTTP 內容或例外文字）：
```json
{"utc":"...Z","component":"kme","event":"etsi014","node":"A","caller":"SAE-BSF","peer":"SAE-NRF",
 "operation":"dec_keys","status":400,"latency_ms":3.1,
 "keys":[{"key_ID":"<uuid>","fingerprint":"<24 hex>"}],
 "code":"key_unavailable_or_unauthorized","reason":"expired"}
```
- `reason`：成功為 `ok`；`dec_keys` 失敗為 `missing`／`expired`／`delivered`／`unauthorized`／`not_ready`；其他錯誤為 KME 的固定錯誤碼、
  `invalid_request` 或 `service_unavailable`。
- `fingerprint` = SHA-256(`<master SAE>|<key_ID>`) 前 12 bytes，與 NF 日誌的 fingerprint 相同，可直接逐筆對上；
  key_ID 本身在 TLS ClientHello 以明文傳送，不是秘密。成功的 `enc_keys`／`dec_keys` 另附 `expires`（UTC）。
- manager 與每個 KME 啟動時輸出 `{"event":"start",...}`，之後每 `QKDN_HEALTH_LOG_INTERVAL_S`（預設 60 s，0 為關閉）輸出
  `{"event":"health","uptime_s":...,"proxy_alive":...}`；KME 另附各 ETSI 操作的請求／成功次數。

## 4. 只接受 PSK（兩種模式都適用）

QKD 目標的 client 端 `CURLOPT_SSL_VERIFYPEER=0`（PSK 握手沒有憑證）。原實作若 server 找不到 PSK 而改用憑證握手，連線會在未驗證身分下建立。
現在 QKD 目標的 SSL_CTX 設 `SSL_VERIFY_PEER` + 一律拒絕的 verify callback：憑證握手失敗並記錄
`[QKDN-PSK] Certificate handshake refused for QKD SBI peer`；PSK 握手不帶憑證，不受影響。

## 5. 握手日誌格式

```
[SBI-TLS] Handshake completed: TLS=TLSv1.3, Group=X25519MLKEM768, Cipher=TLS_AES_256_GCM_SHA384, PSK=yes, Peer=udm.open5gs.org, KEX=psk_dhe_ke
[SBI-TLS] Handshake completed: TLS=TLSv1.3, Group=none, Cipher=TLS_AES_256_GCM_SHA384, PSK=yes, Peer=udm.open5gs.org, KEX=psk_ke
```
`PSK=`、`Peer=`、`KEX=` 附加在 `Cipher=` 之後；只解析 TLS/Group/Cipher 的既有程式不受影響。
預期：classical／pqc 為 `PSK=no, KEX=dhe`；qkd 為 `Group=none, PSK=yes, KEX=psk_ke`；pqc-qkd 為
`Group=X25519MLKEM768, PSK=yes, KEX=psk_dhe_ke`。qkd 組若協商出 (EC)DHE group 會另記
`[QKDN-PSK] OGS_TLS_PROFILE=qkd expects psk_ke …`。
金鑰取用另記 `[QKDN-PSK] SBI client connection key identity fingerprint=…`（每條新連線一筆）與
`[QKDN-PSK] SBI client prefetched key identity fingerprint=…`（每次預取一筆）。

## 6. VM A 驗證清單（在乾淨目錄 clone 本分支，不動現行部署）

1. `gcc -Wall -Wextra -Werror tests/tls-profile-test.c -o /tmp/t && /tmp/t`（四組對應與拒絕無效值）。
2. `sudo ./scripts/smoke-openssl-qkd-psk.sh`：OpenSSL 3.5.4 的 AES-256／SHA-384 外部 PSK——psk_dhe_ke + X25519MLKEM768 成功、
   金鑰不符失敗、psk_ke 成功且 `group=none`。
3. 建置 base 與 NF 映像（同一次建置供四組使用），記錄 image ID。
4. 每組各起一次核心，確認：NF 環境 `OGS_TLS_PROFILE` 正確；握手日誌的 Group、Cipher、PSK、KEX 符合第 5 節的預期。
5. connection-reuse 檢查（qkd 組，`OPEN5GS_SBI_CONN_MAX_AGE_S=0`）：10 UE 註冊後握手數應與 classical 同量級（約十幾次），而非隨請求數增加。
6. 時間門檻檢查（任一組，`OPEN5GS_SBI_CONN_MAX_AGE_S=60`，300 s）：握手數約為「連線數 × 300/60」。
7. 只接受 PSK，分兩個情境驗收（兩者都不得出現 `PSK=no` 的成功握手）：
   - 7a KME 故障：qkd 組讓某 NF 的 `dec_keys` 失敗（例如暫停其 KME）。server PSK callback 取不到金鑰即回傳失敗，
     TLS 直接中止（例如 `SSL routines::bad extension`），不會進入憑證驗證，因此**不會**出現 `Certificate handshake refused`。
   - 7b 憑證回退：讓 QKD client 連到只有憑證、沒有 PSK 的 TLS server，client 應拒絕並記錄 `Certificate handshake refused`。
8. 跨 VM：QKDN overlay 為 WSL 移除了 AMF 38412/sctp 對外埠；VM A 需以自己的 overlay 恢復（VM B 的 gNB 從 192.168.83.130 連入）。
9. 金鑰有效期（第 3.1 節；新映像與新 QKDN bundle）：
   - 單元：`gcc -Wall -Wextra -Werror tests/qkd-slot-test.c -lm -o /tmp/qs && /tmp/qs`（假時鐘：剩 30 s 的 grant＋60 s 後重連、
     最早到期優先、閒置 key 過期後跳過、邊界值）；QKDN `pytest tests/test_grant_expiry_audit.py`（兩端相同 expires、
     delivery window 政策、失敗原因、audit 不含金鑰）。
   - 整合（假時鐘或短期限設定）：讓 KME 發出只剩約 30 s 的 grant（例如暫時把 `delivery_window_seconds` 設 30），NF 以 60 s 重連：
     應出現 `discarded expiring prefetched key`、重連前補鑰，且 0 次 HTTP 400、0 次握手失敗。
   - 已運作一段時間的舊 pool：QKDN 先運作 ≥ 1 小時（材料接近 TTL）再測，不只測剛啟動的池。
   - qkd 與 pqc-qkd 各跑 ≥ 300 s 的 10 UE 診斷：KME audit 的 `dec_keys` 失敗為 0；NF 的 connection key 數 = PSK 握手數（窗口邊界除外）。
   - `docker logs qkd-perf-qkdn-*` 可讀到 start／health 與 etsi014 行，且不含 `"key":`、base64 金鑰或 `PRIVATE KEY`。
10. 補鑰門檻（第 3.1.1 節）：
   - 單元：QKDN `pytest tests/test_grant_expiry_audit.py tests/test_distributed_generation.py`。
   - 整合：新 bundle 啟動並補滿後，不取鑰閒置 ≥ 1 小時（越過第一批的 TTL−1200 s 與 TTL−300 s 時刻），
     每 60 s 記錄各節點 `kme_pool`／各鏈路 `deliverable_bits`：任何時刻各鏈路可發送數都不應降到 0；
     接著在這段時間內跑 qkd 與 pqc-qkd 10 UE 診斷，`enc_keys/insufficient_local_keys` 應為 0。
   - manager `status` 的 `generation.settings` 應顯示 `refresh_ahead_seconds`=900、`refresh_horizon_seconds`=1200。
11. libcurl 緩衝輸入補救（第 3.1.3 節；新 NF 映像，四組共用）：
   - 重現（任何有 Docker 的機器）：`docker build -t curl-h2-repro:local tests/sbi-curl-stall && docker run --rm curl-h2-repro:local /repro/run-forced.sh`。
     `force=1 fix=0` 應卡住，`fix=1` 應為 0 卡住。
   - 整合：pqc-qkd 與 classical 各 10 UE ≥ 60 min，trace 關閉。統計每組 `SBI slow response`、`SBI buffered TLS input without socket event`、
     `Connection timer expired` 的次數，並記錄 client 計時器逾時與註冊失敗都是 0。
     補救次數可以大於 0（代表本來會卡住的請求被放行），但不應有 ≥ 1000 ms 的 SBI 請求（握手或 QKD 等鑰另計）。

## 7. 已知限制

- 2026-11-26 VM A 以 b1dae1b（OpenSSL 3.5.4／libcurl 8.16.0）完成第 1～7 項：四組握手參數符合第 5 節、
  10 UE 連線沿用（qkd／classical 各新增 11 次握手）、60 秒上限 300 秒內 8 條連線各重建 5 次、7a／7b 均 fail-closed。
  第 8 項只確認埠發布與監聽，跨 VM 實際接入待測。
- classical 的日誌 Group 為小寫 `x25519`（OpenSSL 回傳的名稱），比對 group 名稱時須不分大小寫。
- 存活上限在新請求嘗試沿用連線時才檢查，不是背景定時重連；沒有定期 outgoing 請求的 NF（例如 NRF）不會重建。
- QKDN（manager + 9 KME）與核心在同一台 VM，閒置約 0.22 顆 vCPU、290 MiB（峰值約 0.75 顆），會與 NF 競爭 CPU，報告須註明。
- `delivery_window_seconds`=300 會讓剩餘不到 300 s 的材料不再發給 NF（約 TTL 的 8%），只影響金鑰使用率，不影響安全性。
- `refresh_ahead_seconds`=900 讓閒置的池約每 2400 s 換一批（第 3.1.1 節），QKDN 產生負載因此增加，屬 QKDN 元件 CPU，不計入 NF。
- 預取深度固定為 2；若同一目標在補充完成前（毫秒級）需要第 3 條新連線，該握手會被拒絕並記錄 `No prefetched QKD key`。
- `client_run_buffered_input` 是 libcurl 行為的補救，不是 libcurl 本身的修正；正式報告須說明使用的 libcurl 版本（8.16.0）與這個補救，
  並附每場的補救次數與 `SBI slow response` 次數。
- QKDN 為模擬，不代表資訊理論安全。
