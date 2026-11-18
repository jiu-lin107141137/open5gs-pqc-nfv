# UERANSIM 多 UE 開機競態修正（startup-plmn-guard）

## 現象
`nr-ue -n 100 -t 100` 時，4 次 100 UE 試跑中 3 次各有 1 台 UE（898、944、896）在開機時
`Selected cell ... category[ACCEPTABLE]` → `MM-DEREGISTERED/LIMITED-SERVICE`，整場 0 次 Registration Request。
與核心、TLS、gNB 的 SCTP 設定無關（NODELAY 開／關、標準 gNB 都出現）。

## 原因（UERANSIM v3.2.7 原始碼）
- `src/ue/rrc/idle.cpp` `performCellSelection()`：開機後 4 s 內若 NAS 尚未選定 PLMN 就先不選 cell，
  避免在 PLMN 未定時只能以 ACCEPTABLE 類別駐留。
- 這個 4 s 以 `m_startedTime` 計算，而 `m_startedTime` 在 `UeRrcTask` **建構子**設定（`src/ue/rrc/task.cpp`）。
- `-n N` 時所有 UE 在程序啟動時一次建構，再由 `-t` 逐台啟動。開機晚於程序啟動 4 s 的 UE，
  保護早已失效；RRC 若在 NAS 選 PLMN 的同一時刻先選 cell，就會判為 ACCEPTABLE。
- 之後同一 cell 被重新判為 SUITABLE 時，cell ID 不變，NAS 不會收到 ACTIVE_CELL_CHANGED，UE 停在 LIMITED-SERVICE。

## 證據（4 次 100 UE 試跑）
| run | 開機 < 4 s 的 UE | 其中有開機 cell-selection 失敗 | 開機 > 4 s 的 UE | 其中有失敗 | 競態 UE（開機偏移） |
|---|---|---|---|---|---|
| 標準 gNB 60 s | 38 | 0 | 62 | 62 | 898（6.41 s） |
| ctrl-off 60 s | 40 | 0 | 60 | 60 | 944（6.54 s） |
| ctrl-on 60 s | 40 | 0 | 60 | 60 | 無 |
| ctrl-on 300 s | 40 | 0 | 60 | 60 | 896（6.50 s） |
分界剛好在 4.0 s；競態只出現在保護失效的 UE。

## 修正
`docker/ueransim-fix/startup-plmn-guard.patch`：在 `UeRrcTask::onStart()` 重新設定
`m_startedTime = utils::CurrentTimeMillis();`，讓 4 s 保護從每台 UE 實際啟動時開始計算（上游原本的意圖）。
不改任何計時器、狀態檢查或協定行為，不加固定 sleep。單一 UE 或 `-t 0` 時行為不變。

## 映像
- `docker/ueransim-fix/Dockerfile.v2`：同一 UERANSIM commit 1d1e154f，依序套用 `rereg-release.patch`、
  `startup-plmn-guard.patch`；建置時仍執行 release-gate 測試。
- 標籤 `ueransim-ue:v3.2.7-rereg-startup-fix`（sha256:4b5bbebe…）。舊映像 `ueransim-ue:v3.2.7-rereg-fix`
  （sha256:fa624e3f…）與 `Dockerfile` 保留不變。
- 實驗工具改用新映像，結果寫在 `validation-results/latency/uev2/`；舊映像的結果不與新映像混用。

## 驗證計畫（事前判準）
- 6 次 100 UE、60 s（classical 3、pqc 3，全自動 gate）：每次 100/100 UE 送出 Request，0 台 LIMITED-SERVICE。
  修正前發生率約 3/4；若修正無效，連續 6 次無競態的機率約 0.25^6 ≈ 0.02%。
- 開機 > 4 s 的 UE 不再出現開機 cell-selection 失敗（保護有效的直接證據）。
- 10 UE、60 s classical／pqc 各 1 次：結果與修正前同條件一致（無重試、全部成功）。

## 驗證結果（2026-11-19 00:06–00:19 CST，全自動 gate，gNB ctrl-on，60 s）
| 組別 | N | rep | 送出 Request 的 IMSI | LIMITED-SERVICE | 流程成功 | VM A post-check |
|---|---|---|---|---|---|---|
| classical | 100 | 1 | 100/100 | 0 | 600/600 | 600/600 配對、歸零 |
| pqc | 100 | 1 | 100/100 | 0 | 600/600 | 600/600 配對、歸零 |
| pqc | 100 | 2 | 100/100 | 0 | 600/600 | 600/600 配對、歸零 |
| classical | 100 | 2 | 100/100 | 0 | 600/600 | 600/600 配對、歸零 |
| classical | 100 | 3 | 100/100 | 0 | 600/600 | 600/600 配對、歸零 |
| pqc | 100 | 3 | 100/100 | 0 | 600/600 | 600/600 配對、歸零 |
| classical | 10 | 1 | 10/10 | 0 | 60/60 | 60/60 |
| pqc | 10 | 1 | 10/10 | 0 | 60/60 | 60/60 |
- 判準全部達成：6 次 100 UE 皆 100/100、0 台 LIMITED-SERVICE；全部 100/100 正常 switch-off，無需強制停止。
- 開機 > 4 s 的 UE「PLMN 未定」型 cell-selection 失敗由每場約 60 台降為 0；全部 8 場合計只剩 3 次
  「[1] no SI」（cell 的系統資訊尚未收到），2.5 s 後於下一個週期選到 SUITABLE 並正常接入，只延後首次接入。
- 10 UE 結果與修正前同條件一致：無重試、全部成功；重新註冊中位數 15 ms（修正前 ctrl-on 10 UE 為 18–20 ms，
  屬試跑間差異，非本修正目的）。觸發門檻 p99 全部 21.6–24.7 ms，通過。
