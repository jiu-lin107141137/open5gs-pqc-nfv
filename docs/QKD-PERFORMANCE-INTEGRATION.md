# 四組 TLS 比較的整合說明（classical／pqc／qkd／pqc-qkd）

分支 `feat/qkd-performance`：由 `feature/qkdn-nf-test`（a997782）開出，合併 `feat/tls-performance-baseline`（063f402）。
`feat/tls-performance-baseline` 凍結，對應已完成的 classical／PQC 兩個系列，不再修改。

## 1. 四組的定義

由每個 SBI NF 的 `OGS_TLS_PROFILE` 選擇（`lib/sbi/tls-profile.h`）；無效或空值會拒絕，不會退回其他組。

| 組別 | 金鑰交換 | SBI 握手的身分驗證 | 對稱加密 |
|---|---|---|---|
| classical | X25519 | RSA-PSS 憑證 | TLS_AES_256_GCM_SHA384 |
| pqc | X25519MLKEM768 | ML-DSA-65 憑證 | TLS_AES_256_GCM_SHA384 |
| qkd | QKDN PSK + X25519 | QKDN PSK（無憑證） | TLS_AES_256_GCM_SHA384 |
| pqc-qkd | QKDN PSK + X25519MLKEM768 | QKDN PSK（無憑證） | TLS_AES_256_GCM_SHA384 |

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
- KME 金鑰有效期 `key_ttl_seconds` 3600 s，預取金鑰在此期間內可用。
- 金鑰在握手完成後清除；不使用 TLS session resumption（每條新連線都用新的 QKD 金鑰）。

## 4. 只接受 PSK（兩種模式都適用）

QKD 目標的 client 端 `CURLOPT_SSL_VERIFYPEER=0`（PSK 握手沒有憑證）。原實作若 server 找不到 PSK 而改用憑證握手，連線會在未驗證身分下建立。
現在 QKD 目標的 SSL_CTX 設 `SSL_VERIFY_PEER` + 一律拒絕的 verify callback：憑證握手失敗並記錄
`[QKDN-PSK] Certificate handshake refused for QKD SBI peer`；PSK 握手不帶憑證，不受影響。

## 5. 握手日誌格式

```
[SBI-TLS] Handshake completed: TLS=TLSv1.3, Group=X25519MLKEM768, Cipher=TLS_AES_256_GCM_SHA384, PSK=yes, Peer=udm.open5gs.org
```
`PSK=`、`Peer=` 附加在 `Cipher=` 之後；只解析 TLS/Group/Cipher 的既有程式不受影響。QKD 組每次握手都應為 `PSK=yes`。
金鑰取用另記 `[QKDN-PSK] SBI client connection key identity fingerprint=…`（每條新連線一筆）與
`[QKDN-PSK] SBI client prefetched key identity fingerprint=…`（每次預取一筆）。

## 6. VM A 驗證清單（在乾淨目錄 clone 本分支，不動現行部署）

1. `gcc -Wall -Wextra -Werror tests/tls-profile-test.c -o /tmp/t && /tmp/t`（四組對應與拒絕無效值）。
2. `sudo ./scripts/smoke-openssl-qkd-psk.sh`：OpenSSL 3.5.4 的 AES-256／SHA-384 外部 PSK 成功、金鑰不符失敗。
3. 建置 base 與 NF 映像（同一次建置供四組使用），記錄 image ID。
4. 每組各起一次核心，確認：NF 環境 `OGS_TLS_PROFILE` 正確；握手日誌的 Group、Cipher 符合第 1 節；qkd／pqc-qkd 全為 `PSK=yes`。
5. connection-reuse 檢查（qkd 組，`OPEN5GS_SBI_CONN_MAX_AGE_S=0`）：10 UE 註冊後握手數應與 classical 同量級（約十幾次），而非隨請求數增加。
6. 時間門檻檢查（任一組，`OPEN5GS_SBI_CONN_MAX_AGE_S=60`，300 s）：握手數約為「連線數 × 300/60」。
7. 只接受 PSK：qkd 組讓某 NF 的 `dec_keys` 失敗（例如暫停其 KME），該連線應失敗並出現 `Certificate handshake refused`，不得出現 `PSK=no` 的成功握手。
8. 跨 VM：QKDN overlay 為 WSL 移除了 AMF 38412/sctp 對外埠；VM A 需以自己的 overlay 恢復（VM B 的 gNB 從 192.168.83.130 連入）。

## 7. 已知限制

- VM B 只做了編譯檢查（Ubuntu 24.04 容器、OpenSSL 3.0、libcurl 8.5，含與不含 `-DOPEN5GS_QKDN_SBI`）與 OpenSSL 3.0 的 PSK 冒煙測試；未在 OpenSSL 3.5.4／libcurl 8.16 下建置或執行 NF。
- 預取深度固定為 2；若同一目標在補充完成前（毫秒級）需要第 3 條新連線，該握手會被拒絕並記錄 `No prefetched QKD key`。
- QKDN 為模擬，不代表資訊理論安全。
