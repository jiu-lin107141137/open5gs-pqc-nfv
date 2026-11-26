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
- KME 金鑰有效期 `key_ttl_seconds` 3600 s，預取金鑰在此期間內可用。
- 金鑰在握手完成後清除；不使用 TLS session resumption（每條新連線都用新的 QKD 金鑰）。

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

## 7. 已知限制

- 2026-11-26 VM A 以 b1dae1b（OpenSSL 3.5.4／libcurl 8.16.0）完成第 1～7 項：四組握手參數符合第 5 節、
  10 UE 連線沿用（qkd／classical 各新增 11 次握手）、60 秒上限 300 秒內 8 條連線各重建 5 次、7a／7b 均 fail-closed。
  第 8 項只確認埠發布與監聽，跨 VM 實際接入待測。
- classical 的日誌 Group 為小寫 `x25519`（OpenSSL 回傳的名稱），比對 group 名稱時須不分大小寫。
- 存活上限在新請求嘗試沿用連線時才檢查，不是背景定時重連；沒有定期 outgoing 請求的 NF（例如 NRF）不會重建。
- QKDN（manager + 9 KME）與核心在同一台 VM，閒置約 0.22 顆 vCPU、290 MiB（峰值約 0.75 顆），會與 NF 競爭 CPU，報告須註明。
- 預取深度固定為 2；若同一目標在補充完成前（毫秒級）需要第 3 條新連線，該握手會被拒絕並記錄 `No prefetched QKD key`。
- QKDN 為模擬，不代表資訊理論安全。
