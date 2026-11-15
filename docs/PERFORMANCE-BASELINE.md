# 傳統 TLS 與 PQC 效能對照組

兩組共用相同原始碼、映像檔、TLS 1.3 與 TLS_AES_256_GCM_SHA384。
`OGS_TLS_PROFILE` 未設定時預設 `pqc`；只接受 `pqc`、`classical`，空值或拼字錯誤會拒絕建立 TLS context。

| Profile | Group | TLS signature | Certificates |
|---|---|---|---|
| pqc | X25519MLKEM768 | mldsa65 | mldsa-certs |
| classical | X25519 | rsa_pss_rsae_sha256 | rsa-certs (RSA-2048/SHA-256) |

這是整體配置比較，不是單獨 ML-KEM 成本。TLS 憑證鏈及主機名稱驗證仍強制啟用。

## 建置與憑證

在專案根目錄：

```bash
sudo bash scripts/build-hardened.sh
sudo bash scripts/generate-rsa-certs.sh
```

新映像檔不會自動取代現有容器。RSA 憑證腳本不覆寫既有憑證，與 ML-DSA 憑證分開；rsa-certs 已被 Git 忽略。
在 docker-open5gs/.env 增加絕對路徑：

```dotenv
RSA_CERT_DIR=/home/andy/Documents/open5gs-pqc-nfv/rsa-certs
```

## 選擇配置

在 docker-open5gs 目錄，以現有五層 Compose 定義為基底：

```bash
BASE=(sudo docker compose --env-file .env
  -f compose-files/basic/docker-compose.yaml
  -f compose-files/basic/docker-compose.tls.yaml
  -f compose-files/basic/docker-compose.tls13.yaml
  -f compose-files/basic/docker-compose.pqc-mldsa.yaml
  -f compose-files/basic/docker-compose.pqc-mldsa-hardened.yaml)
CLASSICAL=("${BASE[@]}" -f compose-files/basic/docker-compose.perf-classical.yaml)
PQC=("${BASE[@]}" -f compose-files/basic/docker-compose.perf-pqc.yaml)
"${CLASSICAL[@]}" config --quiet
"${PQC[@]}" config --quiet
```

切換會中斷核心服務。先停止獨立 UE、gNB 容器，再明確選定一組；兩組不能同時啟動，因為使用相同容器名稱及網路。

```bash
sudo docker stop ue gnb
"${CLASSICAL[@]}" up -d --no-build --force-recreate
```

回復 PQC：

```bash
"${PQC[@]}" up -d --no-build --force-recreate
```

每次只執行所選組的指令。確認 NRF 和其他 NFs 正常、八個 NF 註冊，再啟動 gNB，確認 NG Setup，最後啟動 UE。
UPF 不使用 SBI TLS，不需 profile。切換不刪除 MongoDB volumes；不要使用 down -v。

## 驗證

新的客戶端握手日誌標籤為 `[SBI-TLS]`（取代 `[PQC-TLS]`）。
先前 REPRODUCE.md 的日誌篩選需一併納入 `SBI-TLS`。
傳統組應協商 TLS 1.3、X25519、RSA-PSS；PQC 組應協商 X25519MLKEM768、mldsa65。

用先前的 s_client 指令驗證時，傳統組改掛載 rsa-certs、改用 `-groups X25519`，PQC 組使用 mldsa-certs 與 `-groups X25519MLKEM768`。
各組驗證正確 CA／主機名稱成功，錯誤 CA、錯誤名稱、TLS 1.2 與另一組的 group 失敗。
獨立 OpenSSL 測試不取代 NF 客戶端的負向測試。
兩組都必須完成單 UE 註冊與 PDU Session，才開始正式量測。

## 本機快速檢查

```bash
cc -Wall -Wextra -Werror tests/tls-profile-test.c -o /tmp/tls-profile-test
/tmp/tls-profile-test
bash -n scripts/generate-rsa-certs.sh
```

完整 Docker 編譯、實際握手及 UE 測試仍需在有 Docker daemon 權限的環境執行。
