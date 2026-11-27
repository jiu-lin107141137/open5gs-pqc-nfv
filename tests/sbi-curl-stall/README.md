# libcurl HTTP/2 + OpenSSL read-ahead 停住的重現

對應 `docs/QKD-PERFORMANCE-INTEGRATION.md` 第 3.1.3 節。只在暫時容器中執行，不屬於 NF 映像，也不需要 Open5GS 或 MongoDB。

```bash
docker build -t curl-h2-repro:local tests/sbi-curl-stall
docker run --rm curl-h2-repro:local /repro/run-forced.sh
```

- `server.py`：HTTP/2 over TLS 測試伺服器（python3-h2）。它會等兩個請求都到齊，延遲 150 ms 後先送後到的 POST、再送 GET，
  兩者合在同一個 TCP 段送出。每個 HTTP/2 frame 各自寫成一筆 TLS record，和 Open5GS nghttp2-server 每個
  `nghttp2_session_mem_send` 片段呼叫一次 `SSL_write` 相同。
- `forced.c`：事件處理方式同 Open5GS `lib/sbi/client.c`，包括 level-triggered epoll、SOCKETFUNCTION／TIMERFUNCTION、
  HTTP/2 prior knowledge、PIPEWAIT、BUFFERSIZE 32768。每輪先送 GET，再在同一條連線送 POST。
  回應落入 kernel 期間 client 不 poll；之後只讓**一筆**傳輸跑一次 timer 路徑（`curl_easy_pause(CONT)` 加
  `socket_action(TIMEOUT)`），再恢復一般 epoll 處理。
  - `force=1`：只跑 POST，它的回應在前，對應 AMF 慢例。
  - `force=2`：只跑 GET。
  - `force=0`：不強制。
  - 第 4 個參數 `fix=1`：啟用與 `client.c` 相同的補救（`client_run_buffered_input`）。
- `stress.c`：隨機交錯的多請求壓力測試（不強制觸發）。

2026-11-27 VM B 結果（每格 20 輪；OpenSSL 3.5.9）：

| curl | force | fix | 卡住（GET） | 補救次數 |
|---|---|---|---:|---:|
| 8.16.0 | 0／2 | 0 | 0 | 0 |
| 8.16.0 | 1 | 0 | 19（新請求一到即放行） | 0 |
| 8.16.0 | 1 | 1 | 0 | 19 |
| 8.23.0 | 0／2 | 0 | 0 | 0 |
| 8.23.0 | 1 | 0 | 20 | 0 |
| 8.23.0 | 1 | 1 | 0 | 20 |

卡住時 `SSL_has_pending()`=1，kernel 收包緩衝是空的（FIONREAD=0）。

限制：觸發方式是人為的，只說明「只跑一筆傳輸」的那一輪會留下資料。AMF 裡是哪個 timer 或事件造成那一輪，沒有直接證據。
`stress.c` 在 8.16.0 跑約 4.5 萬次隨機交錯請求都沒有卡住，說明自然發生率很低，和 VM A 約每 5 萬次出現 1 次相符。
