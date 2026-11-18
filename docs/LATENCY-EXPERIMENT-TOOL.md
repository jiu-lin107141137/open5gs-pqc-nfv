# VM B UE 註冊延遲實驗工具（設計說明）

工具：`scripts/run-latency-experiment.py`（模組 `scripts/latency/`）。
計畫依據：`docs/LATENCY-EXPERIMENT-PLAN.md`（修訂版 2，含 VM A 審閱決定）。
狀態：工具與離線測試完成；尚未對真實核心執行任何試跑。

## 1. 多 UE 方式：單一容器、單一 nr-ue 程序（-n N -t stagger）
- UERANSIM v3.2.7 `-n N`：以設定檔 IMSI 為起點自動遞增 IMSI／IMEI（…891 起）；N>1 時每行日誌前綴
  `<IMSI>|nas`，可逐 UE 配對（原始碼 `ue.cpp`、`ue/types.hpp`；**10 UE 試跑時須實測確認**）。
- `-t stagger_ms`：UE i 於程序啟動後 i×stagger 開機；stagger = floor(10000/N) ms，排程使用同一值。
- 優點：資源最省、日誌單一來源、單一 CLI 埠。缺點：一個程序崩潰影響全部 UE（偵測後整場標異常）。
- 每台 UE 仍有獨立 NAS／RRC 狀態與 TUN（uesimtunX）。
- 若 10 UE 試跑發現單程序方式有問題，再評估多容器（每容器數台 UE）。

## 2. 觸發機制：UDP CLI 直連（不使用 docker exec）
- UERANSIM CLI 為 127.0.0.1 上的 UDP 協定（`lib/app/cli_base.cpp`），埠寫在容器內 `/tmp/UERANSIM.proc-table`。
- 工具以 `setns()` 進入 UE 容器網路命名空間建立 socket 後返回主機命名空間；每次觸發只是一個 UDP 封包。
- 實測（ue-vmb-1，`status` 指令 50 次）：RTT p50 0.63 ms、p99 16.8 ms（docker exec 為數十～數百 ms）。
- 記錄：預定時間、送出時間（UTC＋單調）、lateness、CLI 回應 RTT、UE 日誌 `Starting de-registration` 時間。
- 排程門檻候選：trigger lateness p99 < 50 ms（summary 報告是否通過；試跑後定案，正式期間不改）。

## 3. 排程
- T0 = 啟動 UE 容器前一刻（單調時鐘＋UTC 同時記錄）。
- UE i 首次接入（k=0）預定 T0 + i×stagger：由 UERANSIM `-t` 開機錯開；實際首次 Request 另含容器啟動與
  cell search（實測可達約 2.5 s），偏差在 registrations.csv 可見，與觸發偏差分開。
- UE i 第 k 次觸發（k≥1）預定 T0 + i×stagger + k×10 s，固定排程、不漂移；只排程預定時間 < T0+300 s 者。
- 觸發時若 UE 未恢復（未見 PDU 成功或流程仍在進行）→ 不送 `deregister normal`，記為
  `skipped: ue_not_recovered:<原因>`；遲到超過 1 s → `skipped: trigger_late`；CLI 錯誤 → `skipped: cli_error`。
- 不以重啟容器代替解除註冊。

## 4. 事件配對與量測定義
- 每台 UE 一個 tracker；每個流程（initial／rereg）有自己的 flow_id。事件依 IMSI 前綴歸屬，依時間附到目前流程。
- 主要延遲：流程第一次 `Sending Initial Registration` → `Registration accept received`（UE 內部日誌時間，ms 精度）。
  重試時仍從第一次算起；不扣除約 200 ms。
- `Registration Accept ignored`、NAS timer、PDU、TUN、錯誤都記在流程內；流程結束後的事件記為 late_events。
- PDU Session 不納入延遲，但作為「恢復」條件。

## 5. 逾時與收尾（固定值，寫入 metadata；不可為結果調整）
| 名稱 | 值 | 起點 → 終點 |
|---|---|---|
| dereg_s | 15 s | 觸發送出 → De-registration is successful（T3521 = 15 s） |
| initial_request_s | 30 s | 開機預定 → 首次 Request |
| registration_s | 40 s | 首次 Request → 註冊成功（涵蓋 T3510 15 s＋T3511 10 s＋再一次嘗試） |
| pdu_s | 20 s | 註冊成功 → PDU 成功（T3580 = 16 s） |
| drain_s | 60 s | T0+300 s 後等待進行中流程的上限；逾時標 `incomplete:drain_deadline` |
- 窗口：首次 Request ∈ [T0, T0+300 s) 的流程計入；其餘列為 outside_window。
- 無 Accept 的流程 latency 留空，不填 0。

## 6. NAS timer 分類（記錄，不自動判失敗）
T3510／T3511／T3580 = retry；T3521 = dereg 重送；T3502／T3346 = failure backoff；T3512 = 週期註冊（窗口內不預期）；
其他 = other。REREG-GATE 5 s 無 release → 該流程 `failed:gate_timeout`，UE 保持阻擋（之後觸發記為未恢復）。

## 7. 執行異常（整場中止、保留、不算有效場次）
每秒檢查：ens33 位址、UE bridge 閘道 IP、牆鐘／單調時鐘漂移 > 0.5 s、gNB／UE 容器存活、tcpdump 存活；
每 15 s 與結束時檢查 journal：`Clock change detected`、NetworkManager `reason 'sleeping'`、`PM: suspend`。
狀態：COMPLETED／INTERRUPTED（Ctrl+C）／EXEC_ANOMALY／EXEC_ERROR／ENV_ANOMALY（結束時才發現 journal 異常）。

## 8. 每場重設
1. 前一場：所有 UE `deregister switch-off` → UE 容器結束（最後一台 switch-off 後 nr-ue 自行 exit）→ 停 gNB。
2. VM A：保存證據、檢查清理、重建指定 TLS 核心並驗證。
3. 操作者確認（第一場 `--core-ready`；之後每場互動輸入組別名稱）。
4. VM B：同一 gNB 容器重新啟動，須 NG Setup 成功；建立**新的** UE 容器（同映像、同設定）。
- 訂閱與 SQN 不重設；UE 程序重啟後 SQN-MS 為 0，首次認證可能重新同步（標記於首次接入）。
- 限制：無 UE 暖機 ≠ 全冷 TLS（核心重建後 NF 可能已建立 SBI TLS 連線）。
- UE 容器保留（lat-ue-<run_id>），不自動刪除。

## 9. 輸出（每場獨立目錄，不覆蓋）
`validation-results/latency/<trial|formal>/<profile>/ueNNN/repK/<run_id>/`
- metadata.json、status.json、summary.json
- schedule.csv、registrations.csv、attempts.csv、resources.csv（VM B 每秒 CPU／load／記憶體、nr-ue／nr-gnb CPU）
- ue.log、gnb.log（原始 docker -t 日誌）、runner.log、ngap-gtpu.pcap（可用 `--no-pcap` 關閉，兩組須一致）
- 只有 COMPLETED 算一場；其他狀態保留，下次以新 run_id 重做同一 repK。
- `--formal` 才寫入正式樹，且要求 `--duration 300`；git 有未提交變更時須 `--allow-dirty`（記錄於 metadata）。

## 10. 驗證狀態
- 單元測試 13 項（解析、配對、重試延遲從第一次算、逾時不填 0、窗口邊界、IMSI 前導零、續跑不覆蓋）：通過。
- 執行流程模擬 6 項（假 UERANSIM：正常、慢 UE 跳過不延後、註冊逾時、收尾期限、環境異常中止、Ctrl+C）：通過。
- 真實環境：CLI 直連（status）與 preflight 已驗證；尚未對核心做任何註冊試跑。

## 11. 10 UE 試跑後的修正（2026-11-18）
試跑：trial-classical-ue010-r1-20261118-190617（COMPLETED，59/59 成功；1 個排程 skipped）。發現並修正：
1. **-t 開機順序不是 IMSI 順序**：UERANSIM 以 unordered_map（ConcurrentMap）迭代啟動 UE，實際順序
   900→898→897→896→899→895→894→893→892→891。原工具假設 891 先開機 → 首次接入預定與實際差 ±10 s，
   891 首次觸發落在其接入前 → 被跳過。修正：proc-table 與啟動迴圈使用同一迭代順序，工具讀取 proc-table
   順序作為排程索引（metadata `ue_start.start_order`）。
2. **T0 改為 proc-table 寫入時間**（nr-ue 在 -t 啟動迴圈前一刻寫入；以檔案 mtime 取得），
   不再用 `docker start` 呼叫時間（本次 docker start 約 1 s）。docker start 呼叫／返回時間另記。
3. **CLI 改為非同步**：每 UE 一個 socket、送出不等回覆，回覆由背景執行緒記錄 RTT 與錯誤；
   主迴圈不再被 CLI 阻塞（10 UE 試跑同步模式 RTT 最大 71 ms）。
4. 注意：-t 啟動迴圈期間 UERANSIM 持有 UE map 鎖（約 N×stagger = 10 s），期間 CLI 指令會被延後；
   第一個觸發在 T0+10 s，故僅可能影響最早幾個觸發，已由 UE 日誌 dereg 開始時間記錄。
5. 結果目錄父層權限：改為一併 chown 到 SUDO 使用者。
無 gNB 自我測試（不送任何註冊）：proc-table 順序＝實際啟動順序；各 UE 首行日誌在 T0+i×stagger 後 0.7–9.7 ms。

## 12. 100 UE 試跑後的決定（2026-11-18，使用者）
試跑：trial-classical-ue100-r1-20261118-202751（COMPLETED；594/594 成功；UE 898 未註冊）。
1. **UE 開機競態（ACCEPTABLE cell → LIMITED-SERVICE）**：選 a，照實記錄並保留。summary `load` 區塊列出
   `ues_never_registered`、`ues_entered_limited_service`、`load_deviation`；該場仍有效但被標記，有效負載 = 有 Accept 的 UE 數。
   未送出 Request 的流程以預定時間計入窗口分母。
2. **開機錯開維持 10/N**（依論文）。UERANSIM -t 啟動迴圈持有 UE map 鎖，最早數個觸發會被延後
   （100 UE 試跑 6 次，最大 678 ms）；schedule.csv 以 `planned_during_startup_loop` 標記，**不排除**。
3. **排程門檻改用 UE 端時間**：`Starting de-registration`（UE 日誌）− 預定時間，全部已執行觸發的 p99 < 50 ms。
   工具送出延遲與「排除啟動期間」的 p99 僅作參考。60 s 試跑樣本少，啟動期間佔比 > 1% 時 p99 會落在其上；
   300 s 正式場次約 0.2%。
4. **進行 SCTP 200 ms 假說的對照驗證**（見 §13）。

## 13. SCTP 對照實驗（僅試跑）
- 映像 `ueransim-gnb:v3.2.7-sctpctrl`（sha256:d194a0e4…），`docker/ueransim-gnb-ctrl/`：由同一 UERANSIM commit 自行建置
  nr-gnb；修補只在 `SctpClient` 建立後，若環境變數 `UERANSIM_SCTP_NODELAY=1` 則 `setsockopt(SCTP_NODELAY)`，
  並在日誌印出 `[SCTP-CTRL]` 標記。兩臂同一 binary，只差此環境變數。
- 容器：`gnb-ctrl-off`（=0）、`gnb-ctrl-on`（=1），設定檔、host network 與 gnb-vmb 相同。
- 工具：`--gnb-variant ctrl-off|ctrl-on`（`--formal` 時拒絕）；啟動時核對 `[SCTP-CTRL]` 標記，不符即中止；
  結果寫入 `validation-results/latency/sctpctrl-<variant>/trial/...`。
- 自我測試（無網路，AMF=127.0.0.1）：env=0／1 標記正確，setsockopt 成功。
- VM A 不改任何 SCTP sysctl。
- 預定矩陣（classical、60 s、每臂 1 場、每場前 VM A 重建核心，ABBA 順序）：
  ctrl-off 10 UE → ctrl-on 10 UE → ctrl-on 100 UE → ctrl-off 100 UE。
- 事前判準：
  - (a) 自建等效：ctrl-off 的重新註冊延遲分布與標準 gNB 相同條件試跑相近（10 UE 中位數差 < 10%；100 UE 同樣呈雙峰）。
  - (b) 假說支持：ctrl-on 時，UE 送出 Request → ens33 上 InitialUEMessage 間隔在 ≥ 95% 的重新註冊中 < 5 ms，
    且 10 UE 重新註冊中位數下降約 200 ms。
  - (a)(b) 任一不成立 → 假說不成立或需另行解釋，照實報告。
- 結論只說明「約 200 ms 等待的來源」，不改變正式場次使用的 gNB，除非使用者另行決定。

## 14. 正式場次的 gNB（決定 2026-11-18）
- 對照實驗結論：(a) 自建 gNB（NODELAY 關）與標準 gNB 等效；(b) NODELAY 開時「UE Request → 線上 InitialUEMessage」
  ≥ 99% < 5 ms，10 UE 重新註冊中位數 223 → 18 ms，100 UE 雙峰消失（p95 244 → 33 ms）。
  約 200 ms 等待的成因 = gNB 未設 SCTP_NODELAY（已證實）；對端 Delayed SACK 部分為推論（VM A 未調 sysctl）。
- **主要系列（正式）**：`--gnb-variant ctrl-on`（預設）＝ 自建 `ueransim-gnb:v3.2.7-sctpctrl`（sha256:d194a0e4…），
  `UERANSIM_SCTP_NODELAY=1`。結果：`validation-results/latency/sctpctrl-ctrl-on/<trial|formal>/...`。
- **補充系列（之後有時間）**：`--gnb-variant standard`（ghcr 第三方映像、UERANSIM 預設），正式模式允許，結果在原本的
  `validation-results/latency/<trial|formal>/...`。
- `ctrl-off` 只用於對照，正式模式拒絕。
- 同一系列的 classical 與 pqc 必須使用相同 gNB 變體；metadata 記錄 `gnb_variant`、`gnb_series`、`gnb_build`
  （來源 commit、patch 路徑、環境變數、變更內容），啟動時核對 `[SCTP-CTRL]` 標記。
- 報告須寫明 gNB 為自建且只改 SCTP_NODELAY，附對照實驗數據；絕對延遲不可直接與使用 UERANSIM 預設的研究比較，
  只比較同系列內 PQC 與 classical。
- patch sha256 3129e749…，Dockerfile sha256 e8519fae…（docker/ueransim-gnb-ctrl/）。

## 15. 設定檔位置
- VM B 的 gNB／UE 設定追蹤於 `docker-open5gs/configs/vmb/`（gnb-vmb.yaml sha256 84d3e3a4…、
  ue-vmb-imsi-001011234567891.yaml sha256 52216bb3…），與 2026-11-17 起實際使用的檔案內容相同。
- 工具預設 `--ue-config` 改為追蹤副本；既有 gNB 容器（gnb-vmb、gnb-ctrl-on、gnb-ctrl-off）仍掛載
  validation-results 內的原檔，內容相同，metadata 記錄實際掛載路徑與 sha256。
- 金鑰全為 0，只限隔離模擬環境。

## 16. 矩陣自動化與 VM A gate（VM B 端，2026-11-18）
- 介面：`docs/VMA-GATE-INTERFACE.md` v1；客戶端 `scripts/latency/vma.py`，矩陣 `scripts/latency/matrix.py`。
- 順序檔：`--make-plan OUT.json`（每個 N 依序；rep 奇數 classical→pqc、偶數 pqc→classical）；
  含 sha256，執行時被修改即拒絕；執行時複製到 `validation-results/latency/matrix-logs/<plan>-<time>/`。
- 執行：`sudo python3 scripts/run-latency-experiment.py --matrix PLAN.json --vma-user <VM A 帳號> [--max-runs K]`。
  每場：preflight → gate `status` → `prepare`（須 profile_verified、基準 0、訂閱數 ≥ N）→ 跑一場 →
  `post-check`（Session 配對、數量等於 VM B 計得的 PDU 成功數、計數歸零）→ 下一場。
  任一不符即停止整個矩陣；跑失敗時呼叫 `abort`。不自動重試、不跳過、不改順序。
- 只有 status=COMPLETED 且 `vma.json` 的 `vma_ok=true` 才算一場有效重複；續跑時自動略過。
- 每場目錄另存 `vma.json`（status／prepare／post-check 原始回應）；每次 gate 呼叫完整記錄在 `vma-calls.jsonl`。
- SSH：專用金鑰 `~/.ssh/vmb_to_vma_latency`、`StrictHostKeyChecking=yes`、獨立 known_hosts
  （`--vma-pin-hostkey SHA256:...` 掃描後與 VM A 回報的指紋比對一致才寫入）、BatchMode、IdentitiesOnly。
- 驗收：`--vma-selftest`（status 必須成功；`ls`、`status; id`、`bash`、錯誤參數等必須 exit 2）。
- 測試：`tests/latency/fake_gate.py`（同規格的假 gate）＋ `test_vma_matrix.py`；全部 29 項通過。

## 17. 正式前驗收（2026-11-18，全自動，gNB ctrl-on）
- TLS 內容檢查：prepare 的 `tls_evidence` 必須符合組別（classical：TLSv1.3／X25519／RSA-PSS；
  pqc：TLSv1.3／X25519MLKEM768／ML-DSA-65；驗證 OK），否則停止；只信 `profile_verified` 不足。
- 排程門檻規則（決定）：50 ms 定案；未通過照實記錄並標記 `flags: schedule_gate_failed`，場次仍有效。
- 試跑：
  | run | 結果 | VM A prepare TLS | 註冊延遲 p50/p95（重新註冊） |
  |---|---|---|---|
  | classical 10 UE 60 s（…-233343） | COMPLETED、vma_ok、60/60 | X25519／rsa_pss_rsae_sha256 | 20／47.8 ms |
  | pqc 10 UE 60 s（…-234108） | COMPLETED、vma_ok、60/60；VM A 自動 classical→pqc | X25519MLKEM768／mldsa65 | 19／29.2 ms |
  | classical 100 UE 300 s（…-234346） | COMPLETED、vma_ok；2970/2970 成功；UE 896 開機競態（load_deviation） | X25519／rsa_pss_rsae_sha256 | 20／35.5 ms |
- 300 s／100 UE：門檻 p99 23.7 ms（2871 次觸發，開機期間 2 次）通過；VM B CPU 最高 42.8%；可用記憶體前後
  9844→9858 MB；封包 62058/62058；VM A post-check 2970 次 Session 配對歸零；每場約 27 MB。
- UE 開機競態（ACCEPTABLE cell → LIMITED-SERVICE）在 4 次 100 UE 執行中出現 3 次（各 1 台：898、944、896），
  NODELAY 開關皆有；依決定照實記錄（flags: load_deviation）。

## 18. UE 映像 v2（2026-11-19）
- 修正 `-n/-t` 開機競態：`docs/UERANSIM-STARTUP-PLMN-GUARD-FIX.md`。新映像 `ueransim-ue:v3.2.7-rereg-startup-fix`
  （sha256:4b5bbebe…，`docker/ueransim-fix/Dockerfile.v2`）。
- 工具預設改用 v2；結果寫入 `validation-results/latency/uev2/`；preflight 同時檢查 v1／v2 UE 容器不得在執行。
- metadata `images.ue.patches` 記錄套用的修補。
- 驗證：6 次 100 UE＋2 次 10 UE 全自動試跑，全部 100/100（或 10/10）註冊、0 台 LIMITED-SERVICE。
- 正式 66 場須以 v2 重新產生順序檔（舊的 formal-ctrl-on-full.json 內容相同但結果樹不同，可直接沿用）。
