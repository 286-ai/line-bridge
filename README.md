# LINE Bridge — 286 ↔ 小m 通訊橋（大腦服務 v1）

286 的 LINE 官方帳號「286 一個人的武林」（Bot basic ID @901zvzhm，Messaging API Channel ID 2009773214）與小m 之間的通訊橋：

- 286 從 LINE 傳訊 → 本服務收下、驗簽、入匣 → 小m 拉訊息來讀並回覆
- 小m 有事找 286 → 透過本服務 push 到 286 的 LINE

內容不限主題（原「美股追蹤」只是舊名，頻道已改名，橋的用途是通用通訊）。

**現況：v1 本機版已完成並通過本機測試。尚未部署、尚未接真實 LINE 帳號**（上線收尾步驟見文末）。

## 架構

```
286 的 LINE App
   │  傳訊息
   ▼
LINE 平台 ──Webhook(HTTPS POST + X-Line-Signature)──► 本服務 POST /webhook
                                                          │ 驗簽 HMAC-SHA256
                                                          │ 只收 text message 事件
                                                          ▼
                                                     data/inbox.db (SQLite 收件匣)
                                                          │
   小m ◄── GET /inbox 拉訊息 ─────────────────────────────┘
   小m ── POST /send ──► 本服務 ──► LINE API /push ──► 286 的 LINE
   （即時回覆則走 replyToken → LINE API /reply）
```

## 端點

| 方法 | 路徑 | 說明 |
|---|---|---|
| POST | `/webhook` | LINE Webhook。驗 `X-Line-Signature`（HMAC-SHA256 + channel secret，secret 只讀環境變數）；只處理 text message 事件入匣，其餘事件寫 `logs/events.log` 後忽略 |
| GET | `/health` | 健康檢查，回 `{"ok": true, ...}` |
| GET | `/inbox?limit=N` | 本機讀收件匣（最新在前，預設 20 則） |
| POST | `/send` | 推播。Body：`{"text": "...", "to": "<userId 可選>"}`，未給 `to` 時用 `OWNER_LINE_USER_ID` |

回覆/推播函式在 `server.py`：`reply_message(reply_token, text)`、`push_message(user_id, text)`，呼叫 `https://api.line.me/v2/bot/message/reply` 與 `/push`。

**Mock 模式**：未設定 `LINE_CHANNEL_ACCESS_TOKEN` 時自動啟用——不真的呼叫 LINE，把「將送出的內容」寫進 `logs/outbound.log`（含 api 路徑、payload、mode=mock），流程可完整跑通。

## 環境變數（只列名稱，值不寫進任何檔案）

| 變數 | 說明 |
|---|---|
| `LINE_CHANNEL_SECRET` | 頻道密鑰，Webhook 驗簽用 |
| `LINE_CHANNEL_ACCESS_TOKEN` | 頻道存取權杖，reply/push 用；未設定 = mock 模式 |
| `OWNER_LINE_USER_ID` | 286 的 LINE userId（push 預設對象；286 傳第一則訊息後可從收件匣得知） |
| `PORT` | 監聽埠，預設 8080（部署平台會注入自己的 PORT，程式直接讀） |
| `AUTOREPLY_TEST` | 測試模式：設 `1` 時，文字訊息入匣後立刻回覆固定測試文字「收到 ✅ 這是『286 一個人的武林』通訊橋的測試回覆，橋已通。」；未設或 `0` 時無此行為 |

技術選型：Python 3 標準庫 only（http.server + sqlite3），零付費套件、零外部相依。

## 本機啟動

```bash
cd ~/workspace/line-bridge
export LINE_CHANNEL_SECRET='<從 Secure Vault 取>'
# 本機 mock 測試可不設 token：
python3 server.py
# 健康檢查： curl http://127.0.0.1:8080/health
# 看收件匣： curl 'http://127.0.0.1:8080/inbox?limit=5'
# 推播(mock)： curl -X POST http://127.0.0.1:8080/send -d '{"text":"測試"}'
```

## 本機測試結果（2026-12-24 晚，test_local.py）

用測試 secret 計算正確簽章、送模擬 LINE webhook 事件，八項全過：

- PASS GET /health 回 ok
- PASS 正確簽章文字事件 → 200 且入匣（stored=1）
- PASS GET /inbox 讀得到剛才的訊息（文字/userId 對）
- PASS 錯誤簽章 → 拒絕（HTTP 401）
- PASS 非文字事件（follow）→ 接受但不入匣（stored=0，另有 events.log 記錄）
- PASS POST /send（mock）→ outbound log 有 push 記錄
- PASS reply_message（mock）→ outbound log 有 reply 記錄
- PASS AUTOREPLY_TEST=1 → outbound log 有固定測試回覆

重跑：`python3 test_local.py`（測試資料會留在 data/inbox.db 與 logs/，屬本機測試痕跡）。

## Render 部署設定

程式碼在 GitHub 私有 repo `286-ai/line-bridge`。在 Render 建 Web Service 連此 repo 時：

| 項目 | 設定 |
|---|---|
| Build Command | 留空（純 Python 3 標準庫，免安裝、無相依） |
| Start Command | `python3 server.py` |
| 環境變數 `LINE_CHANNEL_SECRET` | 頻道密鑰（值只放 Render 後台，不進 repo） |
| 環境變數 `LINE_CHANNEL_ACCESS_TOKEN` | 頻道存取權杖（同上） |
| 環境變數 `AUTOREPLY_TEST` | 測試期設 `1`（收到訊息自動回固定測試文字驗橋）；正式期移除或設 `0` |
| 環境變數 `PORT` | Render 自動注入，不用手填（程式讀 `PORT`，本機預設 8080） |

部署取得 `https://<服務名>.onrender.com` 後，Webhook URL 填 `https://<服務名>.onrender.com/webhook` 回 LINE 後台（步驟見下節）。

## 上線收尾步驟（待 286 在場授權後才做）

1. **取憑證**：在 LINE Developers Console（頻道 2009773214）讀 Channel secret、發行長期 Channel access token。需 286 在場授權；憑證進 Secure Vault / 部署環境變數，**不落明文檔案**。
2. **部署**：把本服務部署到雲端取得公開 HTTPS 網址（候選：Cloud Run 免費額度，經 Antigravity 部署；部署前先向 286 說明額度與成本）。
3. **回填後台**：在 Developers Console 的 Messaging API 設定填 Webhook URL（`https://<部署網址>/webhook`）、開啟「Use webhook」，並關閉或保留內建 Auto-reply 需一併確認（避免與橋的回覆打架）。
4. **實測**：286 用自己的 LINE 對「286 一個人的武林」傳一則訊息 → 確認入匣、小m 讀得到 → 小m 回覆/push 一則 → 286 在 LINE 收到，完成一來一回驗收。

## 檔案清單

- `server.py` — 服務本體（webhook／inbox／health／send、驗簽、reply/push、mock）
- `test_local.py` — 本機自動測試
- `.env.example` — 環境變數樣板（無值）
- `data/inbox.db` — SQLite 收件匣（執行時建立）
- `logs/outbound.log` — 送出紀錄（mock 與 live 都寫）
- `logs/events.log` — 被忽略的非文字事件紀錄
