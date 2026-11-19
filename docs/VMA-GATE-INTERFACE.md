# VM B → VM A 受限 SSH 介面（vma-latency-gate）規格 v1

目的：讓 VM B 的 `run-latency-experiment.py` 在每場前後自動呼叫 VM A 的固定步驟，取代人工轉貼。
VM B 只能呼叫下列動作；**不能**取得 shell、執行任意指令或轉送連線。
本文件是介面約定；VM A 端腳本由 VM A agent 實作與測試，VM B 不代為修改 VM A。

## 1. 金鑰與授權（VM A 設定）
- VM B 專用金鑰（新產生、只用於此介面，私鑰不離開 VM B）：
  ```
  ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICKrv3R79YokzwFHSuDZeKJIPF6ps38Tle872HsvKHCZ vmb-latency-gate (VM B 192.168.83.130 -> VM A, restricted)
  SHA256:F4wLxxCS6OjYKfGAHilcPolwj1nLuLGWWcGPTnKyLio
  ```
- VM A 執行帳號的 `~/.ssh/authorized_keys` 加一行（路徑依 VM A 實際放置）：
  ```
  restrict,from="192.168.83.130",command="/usr/local/bin/vma-latency-gate" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICKrv3R79YokzwFHSuDZeKJIPF6ps38Tle872HsvKHCZ vmb-latency-gate
  ```
  `restrict` 關閉 PTY、轉送、agent／X11；`command=` 強制只執行 gate，VM B 傳入的字串只出現在 `$SSH_ORIGINAL_COMMAND`。
- 撤銷：刪除該行即可。
- 若 gate 需要 root（docker），以 sudoers 只允許該帳號 `NOPASSWD` 執行 gate 本身或其固定子腳本；
  不修改 docker socket 權限、不開放一般 sudo。
- VM B 端會記錄 VM A 的 host key 指紋（請 VM A 回報 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`）。

## 2. 呼叫格式
`ssh -i ~/.ssh/vmb_to_vma_latency <user>@192.168.83.133 '<verb> <args...>'`
- gate 解析 `$SSH_ORIGINAL_COMMAND`，以空白分割，**每個參數用固定正規式驗證**，不符即回錯誤；絕不 eval／交給 shell。
- stdout：**只輸出一個 JSON 物件**（UTF-8，單行或多行皆可）；人類可讀日誌寫到 VM A 證據目錄或 stderr。
- exit code：0 = `ok:true`；1 = 步驟失敗（`ok:false`，含 `error`）；2 = 參數錯誤／不允許的動作；3 = 忙碌（已有動作執行中）。
- 同時間只允許一個動作（檔案鎖）；每個動作有內部逾時，逾時回 `ok:false`。
- 參數正規式：`profile` = `classical|pqc`；`run_id` = `^[a-z0-9][a-z0-9-]{5,80}$`；
  `utc` = ISO-8601 UTC（例 `2026-11-18T13:25:37.025Z`，`^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$`）；
  整數 = `^\d{1,7}$`。

## 3. 動作
### `status`
不改變任何狀態。回傳：
```json
{"ok":true,"verb":"status","gate_version":"1.x.y","vma_utc":"...","current_profile":"classical|pqc|null",
 "core_up":true,"maintenance":false,"busy":false,"git_commit":"..."}
```

### `prepare <profile> <run_id>`
在 VM B 已停止 UE／gNB 之後呼叫。VM A 依既有約定：保存上一場證據 → 檢查清理（AMF UE 數、SMF Session 數歸零或回到基準）
→ 重建指定 TLS 組別核心 → 驗證 TLS 握手與對外配置（AMF 38412/sctp、UPF 2152/udp、advertise 192.168.83.133）
→ 記錄基準 → 開始該場監測（CPU／記憶體、TLS 新握手）。回傳：
```json
{"ok":true,"verb":"prepare","run_id":"...","profile":"classical","profile_verified":true,
 "ready_utc":"...","core_rebuilt":true,
 "tls_evidence":{"group":"X25519MLKEM768 或 X25519","sigalg":"...","cert":"...","summary":"..."},
 "baseline":{"amf_registered_ues":0,"smf_sessions":0},
 "subscribers":{"count":100,"first":"001011234567891","last":"001011234567990"},
 "monitoring":{"started_utc":"...","until_utc":"..."},
 "evidence_dir":"<VM A 路徑>","warnings":[]}
```
`profile_verified` 必須是 VM A 實際驗證結果；未驗證或與要求不符時 `ok:false`。

### `post-check <run_id> <t0_utc> <end_utc> <expected_sessions>`
在 VM B 該場清理完成後呼叫（`end_utc` = VM B 清理完成時間；`expected_sessions` = VM B 計得的 PDU Session 成功數）。
VM A 核對窗口內 Session 建立／釋放配對、計數歸零、錯誤／拒絕，停止該場監測並保存。回傳：
```json
{"ok":true,"verb":"post-check","run_id":"...","window":["...","..."],
 "sessions":{"established":594,"released":594,"paired":true,"expected":594,"match":true},
 "counters_after":{"amf_registered_ues":0,"smf_sessions":0,"zero":true},
 "distinct_imsis":99,"core_errors":[],"tls_new_handshakes":{"...":"..."},
 "resources_file":"<VM A 路徑>","evidence_dir":"<VM A 路徑>","warnings":[]}
```
不一致時 `ok:true` 但 `match:false`／`zero:false`，由 VM B 停止後續場次；VM A 自身故障才 `ok:false`。

### `abort <run_id>`
VM B 中止時呼叫：停止該場監測並保存現況，不重建、不清除資料。

## 4. VM B 端行為（工具實作）
- 每場：`status` → `prepare` → 檢查 `ok`／`profile_verified`／基準為 0 → 執行該場 → 收尾 →
  `post-check` → 檢查 `match`／`zero` → 下一場。任一不符：**停止整個矩陣並保存**，不自動重試、不跳過。
- 每次呼叫的完整 JSON、exit code、呼叫與回應 UTC 時間存入該場 `vma-calls.jsonl`。
- 矩陣順序事先寫入計畫檔並記錄；不在執行中改順序。
- 不在 VM A 上做介面以外的任何事。

## 5. 驗收（啟用前）
1. VM A 自測：各動作以本機方式（模擬 `SSH_ORIGINAL_COMMAND`）測試，含錯誤參數、忙碌、逾時。
2. VM B 測試：`status`；嘗試不允許的指令（如 `ls`、`status; id`）必須回 exit 2；確認無法取得 shell。
3. 1 場 10 UE、60 s 試跑全自動走完 prepare → run → post-check，人工核對結果。

## 6. 實作紀錄
- 2026-11-18：VM A gate 啟用（帳號 `vma-gate`，`/usr/local/bin/vma-latency-gate`，host key
  SHA256:KGPaQVGrurMptJJ5IpmyjEQB/MnrGA1jQQRSGOZJ+hM）。VM A 回傳 `gate_version "1.0.0"`；
  VM B 改為只比對主版本（`1`）。
- VM B 驗收：host key 掃描比對一致後固定；7 種非介面指令皆 exit 2；TTY 被拒；
  埠轉送 `administratively prohibited`；只接受 publickey。
- 2026-11-18：gate 1.0.0 的 post-check 回傳 `sessions.paired` 為整數（配對數）。VM B 接受
  `paired:true`，或 `paired` 為整數且 = established = released = expected（= VM B 計得的 PDU 成功數），
  且 `unmatched_established`／`unmatched_released` 皆為空。第一次全自動試跑
  （trial-classical-ctrl-on-ue010-r1-20261118-233119）因舊判定停止，保留為不計數。
- 2026-11-19：VM A gate 1.1.0 加入 SBI 擷取（9 個 SBI NF 間 IPv4 TCP，snaplen 96；
  `monitor/sbi.pcap`、`sbi-bytes.csv`（UTC 每秒、分來源／目的 NF）、`sbi-nf-totals.csv`、
  `sbi-summary.json`；`resources.csv` 新增 `entity=tcpdump`）。post-check 新增 `sbi_bytes_file`、
  `sbi_pcap_file`、`capture_drops`（kernel 丟包）。VM B 對 gate ≥ 1.1 檢查這些欄位，缺漏、丟包 > 0
  或 VM A `warnings` 非空時寫入該場 `vma.json` 的 `flags`，**照實記錄、不停止**。
  驗收試跑：trial-classical-ctrl-on-ue010-r2-20261119-114401、trial-classical-ctrl-on-ue100-r4-20261119-114542，
  皆配對歸零、丟包 0。資料率分析以每秒資料切出 `[t0, t0+duration)`，不用整段監測期間總量。
- 時鐘：兩 VM 各自對網路 NTP 校時，實測相差約 28 ms（同一 InitialUEMessage，VM A 接收時間早於
  VM B 送出時間）。跨 VM 子區間不以兩端時間直接相減；主要延遲指標以 UE 單一時鐘計算，不受影響。
