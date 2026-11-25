# 正式 UE 註冊延遲實驗計畫（修訂版 2，2026-11-18，已納入 VM A 審閱決定）

標示【新增】者為本次補充內容。

## 給 VM A agent：請先回覆的事項
1. 10 UE 試跑訂閱：是否同意下方 IMSI 清單與參數；建立後回報實際 IMSI 清單。
2. 100 UE 編號規則是否可行（見「VM A 配合」）。
3. 【新增】AMF／SMF／UPF 容量：Open5GS `max.ue`、Session/IP pool、UPF 設定是否足以支撐 100 UE × 每 10 秒重新註冊（300 秒內約 3000 次 PDU Session 建立／釋放）。
4. 【新增】PDU IP 與 Session 是否正確回收（VM B 觀察到每輪 IP 遞增：10.45.0.3 → .4 → …）。
5. 【新增】每場之間能否提供：AMF 已註冊 UE 數、SMF Session 數歸零（或回到基準）的查詢方式。
6. 【新增】場次期間 VM A 的 CPU／記憶體（整機與各 NF）每秒取樣，以及 SBI TLS 連線新建紀錄。
7. 【新增】VM A 是否也曾在 2026-11-18 02:58、12:43 CST 前後休眠或暫停；正式場次期間保證不休眠。
8. 【新增】TLS 組別驗證方式與每場可提供的證據（VM B 的 --profile 僅為標記）。
9. 【新增】classical／pqc 切換時 VM A 的核心狀態定義（每場前是否重啟核心），以便兩組一致。

---

## 目前環境
- VM A：192.168.83.133，Open5GS Core，最近確認為 classical。
- VM B：192.168.83.130，gNB（host network）＋修正版 UE（Docker bridge 10.200.0.0/24）。
- 兩組已通過跨 VM 單 UE、10 秒週期 10 輪診斷。
- 約 200 ms 的 SCTP 相關等待仍保留；原因（gNB 未設 SCTP_NODELAY＋VM A Delayed SACK）為待驗證假說。
- 不修改 SCTP_NODELAY、Delayed SACK、T3511 或其他網路參數。
- 【新增】VM B 已設定 NetworkManager 不管理 docker0／br-*／veth*（休眠後 bridge 曾失去 IP）。
  休眠時 ens33 被停用會使 gNB 崩潰（sendto: Network is unreachable，exit 139）。

## 本次範圍
- 只量 UE 註冊延遲；不量 SBI 流量；不做 QKD。
- 單一 Python CLI 工具（不編譯成執行檔）。
- 實驗矩陣：
  - TLS：classical、pqc
  - UE 數：1、10、20、30、40、50、60、70、80、90、100
  - 每條件預設 3 場（--repeats），每場 300 秒，不暖機
  - 每台 UE 每 10 秒解除註冊，立即重新註冊並請求 PDU Session
  - 兩組同一份 UE/gNB 映像、設定、VM 資源
- 先完成工具與 1、10 UE 小規模試跑；不直接跑完整 66 場。
- 【新增】gNB 數量固定為 1 台（所有 UE 共用同一條 gNB–AMF SCTP association），寫入報告限制。

## 操作介面（範例）
```
sudo python3 scripts/run-latency-experiment.py \
  --profile classical --ues 10 --duration 300 --interval 10 --repeats 3
```
- --profile 只是 VM B 預期標記，不是實際 TLS 證據；由 VM A agent 驗證。
- 工具不得切換或重建 VM A。

## 負載與排程
1. N 個不同 IMSI 模擬 N 台 UE，不複製同一 IMSI。
2. 每場先確認核心可達、gNB NG Setup 完成，再設共同 T0。
3. UE i 首次接入目標時間 T0 + i×10/N 秒（i 從 0）。
4. 後續以各 UE 起始時間為基準，每 10 秒觸發解除註冊（固定排程，不漂移）。
5. 單調時鐘排程，記錄 UTC 供跨 VM 對時。
6. 不採「上一輪完成後再等 10 秒」。
7. 記錄預定時間、實際觸發時間、排程偏差。
8. UE 未恢復時不強制解除註冊；記錄未執行排程與原因。
9. 評估多程序／多容器；100 UE 的 0.1 秒間隔不可只靠依序 docker run／docker exec 假定準確。
10. 不以重啟容器代替每輪解除註冊／重新註冊。
11. 【新增】觸發延遲必須量化：
    - 同時記錄「工具發出觸發的時間」與「UE 日誌實際開始解除註冊的時間」。
    - summary 列出觸發偏差的 median／p95／p99／max。
    - 事先定義可接受上限（建議 p99 < 50 ms，試跑後確認）；超過則判定該 N「無法維持排程」，不產出正式數據。
    - 評估在容器內常駐觸發程式，避免每次 docker exec 的開銷。
12. 【新增】多 UE 方式比較後再定案（設計階段提出並驗證）：
    - 單一 `nr-ue -n N` 程序：最省資源；須先驗證日誌能否逐 UE 區分、N 個 TUN 的影響。
    - 每 UE 一個容器：隔離清楚；須驗證 100 容器的開銷與日誌收集方式（不可每 UE 輪詢 docker logs）。
    - 折衷：多容器各跑數台 UE。
    - 必須做 1 → 10 → 100 UE 的 VM B 資源與觸發偏差壓測後才決定。

## 量測定義
- 主要延遲：每輪第一次 Registration Request → UE 接受 Registration Accept。
- PDU Session 不納入註冊延遲，但記錄結果與恢復狀態。
- 首次接入與後續重新註冊都保存，分別標記。
- 保存每次嘗試；重試時不可只取最後一次成功的短延遲。
- 保留完整時間，不扣除約 200 ms 等待。
- 說明 UE 內部日誌時間（ms 精度）與 Docker timestamp 的限制。
- 同一 UE 事件以 IMSI／UE ID 與輪次配對；不靠全檔 grep 次數判斷。
- 【新增】封包拆解為輔助欄位（每次嘗試）：
  - UE 送出 Request → ens33 上 InitialUEMessage
  - ens33 上 InitialUEMessage → 對應 Accept（DownlinkNASTransport／InitialContextSetupRequest）
  - 以 RAN/AMF UE NGAP ID 配對；不得稱為純核心處理時間。
  - 理由：多 UE 共用同一 SCTP association，約 200 ms 等待在多 UE 時可能不固定，需要可分辨。
- 【新增】NAS timer 分類表（實作前定稿）：
  - 正常週期事件、失敗重試（例：T3511 後重送 Registration、T3510 逾時）、
    環境／實作異常（例：REREG-GATE 5 s timeout）分別定義與計數。

## 300 秒窗口與收尾
- 納入首次 Request 落在 [T0, T0+300 s) 的流程。
- T0+300 s 停止新觸發。
- 已開始的流程追蹤至完成或收尾期限。
- 定義並記錄註冊逾時、PDU 恢復逾時、收尾期限；不無限等待，不為通過而調整。
- 未送出 Request 的排程另計。
- 無 Accept 的流程標為 timeout／失敗，不填 0 ms。
- 第 300 秒關閉的程序不算正常完成。

## 正式實驗與診斷的差異
- 一般註冊失敗、重試、拒絕、排程未執行都保存，不刪整場、不只留成功樣本。
- 主機休眠、網路變動、容器崩潰、擷取失敗等：標記環境／執行異常，停止並保存，不算有效正式場次。
- 不把所有 NAS timer 到期當失敗；依分類表處理。
- 異常場次保留並寫明原因，不覆蓋重跑冒充同一場。
- 【新增】環境異常自動偵測（每場開始、進行中、結束時）：
  - journal：`Clock change detected`、NetworkManager `reason 'sleeping'`
  - ens33 位址、bridge 閘道 IP、預設路由
  - gNB／UE 容器狀態與 exit code（例：139）、gNB SCTP 中斷
  - 單調時鐘與 UTC 差值跳動
  - tcpdump 程序存活與寫入
- 【新增】執行前條件：實體主機與 VMware 關閉睡眠／暫停，兩台 VM 皆同。

## 每場重設
- 明確定義 UE／gNB 每場重設方式，所有配置一致。
- 避免上一場 UE 註冊、Session、gNB context 留到下一場。
- 【VM A 決定】每場獨立 run 前統一重建 VM A 核心，流程：
  VM B 收尾並停止 UE/gNB → VM A 保存證據、檢查清理、重建指定 TLS 配置並驗證 → VM B 啟動 gNB → 開始 UE 負載。
- 訂閱與 SQN 保留，不重設。
- 限制：無 UE 暖機 ≠ 全冷 TLS（核心重建後 NF 間可能已因 NRF 註冊等建立 TLS 連線），報告須寫明。
- 若需 VM A 釋放／檢查 Session，先列需求。
- 核心就緒 ≠ 全冷啟動；首次接入可能沿用既有 SBI TLS 連線（含核心重建後 NF 啟動階段已建立者），報告交代。
- 【新增】收尾順序：所有 UE 先 `deregister switch-off`（正常關機解除註冊）→ 確認 → 停 UE → 停 gNB。
- 【新增】場次間由 VM A 確認 AMF UE 數、SMF Session 數歸零或回到基準，結果寫入 metadata。
- 【新增】UE 重啟後首次認證 SQN 重新同步屬預期行為，標記於首次接入，不算失敗。

## 實驗順序與 VM A 狀態【新增】
- classical／pqc 交錯或隨機（例：C-P-P-C 區塊），避免時間漂移偏向某組；記錄實際順序。
- 定義每場開始時 VM A 狀態（核心重啟後 vs 已執行一段時間），兩組一致並記錄。
- 場次間設固定冷卻時間（例：60 s），寫入 metadata。

## 資源監測【新增】
- VM B：每秒取樣 CPU、load、記憶體、各容器 CPU（若用多容器）。
- VM A：同時段整機與各 NF CPU／記憶體（VM A agent 提供）。
- 兩 VM 共用同一實體主機，互相搶資源，列為限制。
- 若 VM B 在某 N 下 CPU 飽和，該 N 結果標記「負載產生端受限」，不當作核心延遲。

## 時間同步【新增】
- 註冊延遲全部用 VM B 時鐘計算，不受跨 VM 偏差影響。
- 跨 VM 對照：每場開始／結束記錄兩邊時鐘偏差（建議改用 chrony 以取得 offset）。

## 統計【新增】
- 同場樣本彼此相關，不把 3 場混成一大批樣本算信賴區間。
- 每場分別計算 median、p95、p99、max、成功率；3 場之間再算變異。
- 首次接入與後續重新註冊分開報告；分母明確（預期排程、實際嘗試、成功、失敗、timeout、重試、未執行）。
- 正式結果不只輸出平均值；原始資料保留。

## 輸出
每場獨立目錄，不覆蓋：
- metadata.json：run ID、profile 來源、N、時間參數、UTC 窗口、commit 與 dirty 狀態、映像 ID、VM 資源、網路與時間同步狀態、配置與重設方式、【新增】執行順序位置、VM A 狀態、環境異常檢查結果
- registrations.csv：每輪事件、延遲、首次／後續、結果、【新增】封包拆解輔助欄位
- attempts.csv：各次嘗試、重試與原因
- schedule.csv：預定／實際觸發、偏差、未執行原因、【新增】UE 日誌實際開始時間
- 【新增】resources.csv：VM B 每秒資源取樣
- 原始 UE/gNB 日誌、必要狀態紀錄
- summary.json／CSV：見「統計」
- 執行狀態：完成、使用者中斷、執行異常及原因
- 封包擷取若啟用：兩組一致、正常終止、寫完緩衝、確認含最後一輪；工具零丟包 ≠ 網路零丟包。
- Ctrl+C 收尾；辨認已完成場次，恢復時不覆寫；不把不連續兩段合併冒充一場。

## 版本可追溯【新增】
- VM B 的 check-reregistration-vmb.py 與新工具目前未提交；正式場次前由使用者決定是否提交，
  使 metadata 的 commit 能精確對應程式版本（工具不自動 commit／push）。

## VM A 配合
- 10 UE 試跑訂閱（提議，待 VM A 確認）：
  - IMSI：001011234567891 ～ 001011234567900（現有 891 沿用，新增 892–900）
  - K／OPc：00000000000000000000000000000000（全零，僅限隔離模擬）；opType OPC
  - Authentication AMF field：8000
  - DNN：internet；SST 1；SD 000001
- 100 UE 編號規則（提議）：001011234567891 + i，i = 0..99（即 …891 ～ …990），參數同上。
- 不假設其他 9／99 個訂閱已存在；新增訂閱由 VM A 執行；VM B 不部署 MongoDB。
- 不從 VM B 自動 SSH 修改 VM A。
- 其他需求見最上方「請先回覆的事項」。

## 執行順序
1. 讀取現有程式，提出多 UE 方式、觸發機制、CLI、資料格式、逾時、每場重設、NAS timer 分類表。
2. 實作並測試排程、事件配對、重試、逾時、窗口邊界、中斷與恢復。
3. 1 UE 短試跑，核對輸出與原始事件一致。
4. 【新增】VM B 資源與觸發偏差壓測（含 100 UE 等級，不量延遲，僅驗證可行性；需 VM A 訂閱就緒）。
5. VM A 訂閱完成後，10 UE 短試跑。
6. 試跑通過並經使用者確認，才執行 300 秒正式場次。
7. 不自行開始全部負載矩陣。

目前不改 VM A，不自動 commit／push，不把 .env、私鑰或實驗產物加入 Git。

## VM A 審閱決定（2026-11-18）
1. 訂閱：10 UE 001011234567891～001011234567900；100 UE 001011234567891～001011234567990；15 位字串保留開頭零；參數沿用提案。
   VM A 尚未新增其餘訂閱，回報實際清單前 VM B 不啟動多 UE。
2. max.ue=1024、10.45.0.0/16；未見不足，但 100 UE 效能及 Session/IP 回收待驗證，不視為容量保證。
3. 每場 run 前重建 VM A 核心（見「每場重設」）。
4. 維持 300 s、不暖機、10 s 固定週期、每條件 3 場；不扣 200 ms；不改 SCTP／T3511。
5. 順序：工具與 1 UE 短試跑 → VM A 訂閱完成 → 10 UE 短試跑 → 逐級增加；10 UE 驗證前不做 100 UE 壓測；不自動跑 66 場。
6. 排程 p99 < 50 ms 為候選門檻，試跑後定案，正式量測期間不可依結果調整。
   逐次封包拆解可先保留原始 pcap 離線處理，不阻擋基本工具。主要指標仍為 UE 端 Request→Accept。
7. VM A 將準備：訂閱與實際清單、每場 Session 基準/清理檢查、TLS 配置與握手證據、同窗口 CPU/記憶體與新握手紀錄（均待實作驗證）。
8. VM A 已確認 11/18 02:58 網路睡眠及 12:42～12:43 時鐘變動，與 VM B 吻合；正式場次前須排除實體主機與 VMware 休眠。
