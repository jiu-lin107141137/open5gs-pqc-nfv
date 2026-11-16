# UERANSIM v3.2.7 重新註冊時序檢查

## 證據與範圍

檢查 validation-results/classical-20s 的 ue.log、gnb.log、amf.log，以及上游 v3.2.7 原始碼。
本次為傳統 TLS 配置。沒有修改模擬器、核心網路或計時器，亦未在本工具環境重新執行容器。
上游標籤程式能解釋日誌；尚未核對第三方映像檔的編譯來源與上游 commit 是否完全相同。

## 已確認的日誌順序

第三次週期：

1. 14:17:48.292：De-registration accept，解除註冊成功。
2. 同毫秒：Sending Initial Registration，進入 MM-REGISTER-INITIATED。
3. 同毫秒：RRC Release received，CM-IDLE，轉入 MM-DEREGISTERED/ATTEMPTING-REGISTRATION。
4. 14:17:48.506：Registration Accept 被忽略，原因為 MM state 不符合。
5. AMF 14:17:48.710：收到 5GMM STATUS Cause[101]，與 UE 的不相容狀態回覆吻合。
6. 14:17:59.220：T3511 到期，重新送出 Registration Request。
7. 14:17:59.238：註冊成功；14:17:59.246：PDU Session Accept。

第一次到最終成功 10,946 ms；最後一次重試到成功 18 ms。不可用後者取代完整恢復時間。
前兩次日誌中的 RRC Release 在新註冊進入 initiated 前處理，分別約 220、222 ms 成功。
同毫秒事件僅能依日誌列序推斷處理順序，不代表已量到線上封包的先後及精確發送時刻。

## 與上游原始碼對照

- dereg.cpp / receiveDeregistrationAccept：約 107–130 行，把 MM 狀態改成 DEREGISTERED_PS；未在這裡等待 RRC Release。
- base.cpp / performMmCycle：約 90–112、159–164 行，選入 NORMAL_SERVICE 後排程初始註冊。
- radio.cpp / handleRrcConnectionRelease：約 193–197 行，切成 CM_IDLE。
- base.cpp / onSwitchCmState：約 325–343 行，CONNECTED → IDLE 時，若 MM 已是 REGISTERED_INITIATED，就中止初始註冊並走 abnormal failure。
- register.cpp / receiveRegistrationAccept：約 231–237 行，非 REGISTERED_INITIATED 就忽略 Accept、回覆 MM Status。
- timer.cpp：約 84–94 行，T3511 到期在 ATTEMPTING_REGISTRATION 中排程重試。

上游來源：
- https://github.com/aligungr/UERANSIM/blob/v3.2.7/src/ue/nas/mm/dereg.cpp
- https://github.com/aligungr/UERANSIM/blob/v3.2.7/src/ue/nas/mm/base.cpp
- https://github.com/aligungr/UERANSIM/blob/v3.2.7/src/ue/nas/mm/radio.cpp
- https://github.com/aligungr/UERANSIM/blob/v3.2.7/src/ue/nas/mm/register.cpp
- https://github.com/aligungr/UERANSIM/blob/v3.2.7/src/ue/nas/mm/timer.cpp

## 結論及限制

高度支持「前一輪連線釋放與新註冊重疊」的時序問題，不是週期到期碰撞：20 秒測試第三次仍在約 11 秒內恢復，沒有下一次 deregister 指令介入。
這不是 TLS 本身錯誤的證據，亦不能以此判斷任何協定端違反標準。
UE 在註冊中遇到 release 走中止路徑，不能簡單刪除狀態檢查或忽略所有 release。

## 後續建議（尚未實作）

建立獨立可重建的 UERANSIM 測試映像，在正常 UE-originated deregistration 後，將自動重新註冊延至舊 RRC 連線釋放已處理（CM_IDLE），保留失敗/逾時處理。
必須檢查 NAS/RRC 任務訊息排序，避免只延遲發送而仍讓舊 release 中止新請求。
不使用任意固定 sleep、調短 T3511 或容器重啟當作修復。
驗證兩種事件順序（Accept 在 Release 前／後）、缺少 Release、一般初次註冊及連線故障，並在兩個 TLS 組使用完全相同模擬器。
先以 20 秒週期重複診斷，再恢復 paper 的 10 秒週期；正式資料仍保留所有重試與失敗。
