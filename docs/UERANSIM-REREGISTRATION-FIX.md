# UE 重新註冊時序修正：建置與驗證

## 變更

本實驗修正版以 UERANSIM v3.2.7 commit `1d1e154f869260b5e98f6905827b1bd9b8663afc` 為基礎。
正常 UE-originated deregistration 的 Accept 到達時，若仍為 CM_CONNECTED，暫停新初始註冊；NAS 處理完 RRC release 後解除等待。
Release 先到達時不增加等待；一般初次註冊不受影響。保留 T3511 與註冊狀態檢查。
若 5 秒仍未收到釋放，記錄一次 `[REREG-GATE] No RRC release within 5s` 錯誤，繼續阻擋新註冊，避免靜默產生無效樣本；要將該輪標記失敗並檢查核心網路，不是無條件 fallback。
這是本地實驗修補，不是宣稱上游或標準已認可的修復。

## 建置

專案根目錄執行：

```bash
set -o pipefail
sudo docker build -t ueransim-ue:v3.2.7-rereg-fix \
  -f docker/ueransim-fix/Dockerfile . 2>&1 | tee build-ueransim-fix.log
```

只建置 UE/CLI，不重建 Open5GS/gNB。建置包含閘門測試及完整 UE/CLI 編譯。
若 Docker 預設橋接 DNS 再次失敗，先處理網路；不要把網路問題當編譯錯誤。

## 明確替換 UE（會暫時中斷此 UE）

確認建置成功後，在 docker-open5gs 目錄執行。僅第一次替換使用 rename；若名稱已存在先檢查，不要覆蓋舊容器。

```bash
sudo docker stop ue
sudo docker rename ue ue-before-rereg-fix
sudo docker run -d --name ue --network open5gs \
  --network-alias ue.ueransim.org \
  --cap-add NET_ADMIN --device /dev/net/tun \
  -v "$PWD/configs/internal/ueransim/ue.yaml:/UERANSIM/config/ue.yaml:ro" \
  ueransim-ue:v3.2.7-rereg-fix \
  -c /UERANSIM/config/ue.yaml
```

gNB、核心網路及訂閱資料保持原樣。啟動後查看 `sudo docker logs --tail=100 ue`，先確認單 UE 註冊及 PDU Session 成功。
新程序首次啟動可能有 SQN 同步，不把首次接入當週期樣本。

## 20 秒週期診斷

在同一個 Bash 終端執行，先做 10 次；目前不是正式效能測試：

```bash
sudo -v
START_TIME=$(date -u +%Y-%m-%dT%H:%M:%SZ)
for i in $(seq 1 10); do
  sudo docker exec ue /UERANSIM/nr-cli imsi-001011234567891 -e status
  sudo docker exec ue /UERANSIM/nr-cli imsi-001011234567891 -e "deregister normal" || break
  sleep 20
done
mkdir -p ../validation-results/rereg-fixed
for name in ue gnb amf; do
  sudo docker logs --since="$START_TIME" "$name" \
    > "../validation-results/rereg-fixed/$name.log" 2>&1
done
sudo docker exec ue /UERANSIM/nr-cli imsi-001011234567891 -e status
sudo docker exec ue /UERANSIM/nr-cli imsi-001011234567891 -e ps-list
```

若出現 timeout、忽略 Accept、狀態不再 registered 或其他錯誤，停止測試保留日誌。
成功標準：10 次都完成註冊與 PDU Session，沒有 gate timeout 或 Accept ignored；需要等待時先出現 waiting 再出現 unblocked，接著才送新 Registration。
僅少量試跑通過不能證明消除所有競態。傳統組及 PQC 組都使用此相同映像重測；之後再驗證 paper 的 10 秒週期。
當前與先前第三方映像編譯鏈不同，不直接混用新舊 UE 數據做 TLS 比較。

## 回復

以下保留修正版容器以供檢查，恢復舊 UE：

```bash
sudo docker stop ue
sudo docker rename ue ue-rereg-fix-stopped
sudo docker rename ue-before-rereg-fix ue
sudo docker start ue
```

## 驗證範圍

儲存庫包含可套用 patch 與 gate 的事件順序/逾時測試。原始碼語法檢查不等於實際 NAS/RRC 整合測試；容器完整編譯、真實訊息順序與反覆接入需依上面步驟驗證。
