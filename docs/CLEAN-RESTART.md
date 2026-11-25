# 從乾淨執行環境重建：固定流程

只重建本專案的容器與網路，保留映像、憑證及 MongoDB named volumes。
本文件是分階段流程；每階段核對通過才進下一階段，不整份一次執行。
先使用 classical 核心網路與同一份修正版 UE；通過週期診斷後再測 PQC。

## 1. 保存現況

在根目錄執行 `bash scripts/backup-before-restart.sh`，不需要 sudo。
保存 Git HEAD/branch/status、未提交 tracked patch、未追蹤且未被忽略的檔案、.env、validation-results。
備份位於專案外的 ../open5gs-restart-backups，權限限制為目前使用者。
不是 MongoDB dump；資料庫 volume 和憑證留在原位置、不刪除。
若備份出錯先停止，不進清理。

## 2. 收集狀態並排除網路管理衝突

保存 docker ps -a、docker network inspect open5gs、docker volume inspect open5gs_db_data/open5gs_db_config。
確認實際 volume 名稱與 Compose 合併設定相符，記錄切換前的 container image IDs。
檢查 NetworkManager 既有設定與有效設定，僅將 br-ogs/docker0 排除管理。
不重啟整個 NetworkManager、不停用 ens33、不把任意 veth 批次接到 br-ogs。
檢查 unmanaged 生效後才進下一階段。保留設定回復步驟。

## 3. 清理本專案執行環境

重新定義 Compose（以 PERFORMANCE-BASELINE.md 的 BASE/CLASSICAL 為準），先 config 驗證。
獨立 ue、ue-before-rereg-fix、gnb 不由核心 Compose 管理，先逐一 inspect 確認身份並保存日誌，再停止、移除。
核心 Compose down 不加 -v、不加 --rmi；若網路仍有 endpoint，逐一查明，不強制移除未知容器。
保留所有其他專案及 Docker 預設 bridge。確認資料庫 named volumes 仍存在。

## 4. 啟動 classical 核心網路

config 確認所有九個 SBI NF profile=classical、RSA mount 唯讀、使用已重建映像。
依序啟動 db → NRF → 其餘 SBI NFs/UPF。每一步查日誌與存活狀態。
驗收：DB ping、八個 NF 註冊、TLS1.3/X25519/RSA-PSS、CA/hostname 驗證成功。
確認 br-ogs gateway IP、bridge ports、跨容器連通正常，並在停止/重新啟動模擬器後仍正常。

## 5. 啟動 gNB 與修正版 UE

gNB 使用既有設定加入 open5gs；先通過 NG Setup，再啟動 ueransim-ue:v3.2.7-rereg-fix。
UE 加 NET_ADMIN 與 /dev/net/tun；唯讀掛載 UE yaml。
驗收：Registration successful、PDU Session successful、TUN IP，無啟動時 DNS 錯誤。

## 6. 週期診斷

先依 UERANSIM-REREGISTRATION-FIX.md 執行 20 秒週期測試。
逐輪確認 gate waiting/unblocked、registration/session、timeout/ignored Accept 等異常。
發現異常先停止，不重複觸發尚未恢復的 UE。20 秒只是診斷；之後才驗證 10 秒與正式量測。
相同修正版 UE 同時用於 classical/PQC，舊 UE 的數據不直接混入。
