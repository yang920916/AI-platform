# 工具間助理（assistant-system）

AI 工具間首頁的浮動 chatbot：員工提問 → 以**提問者本人的身分**查 RAG → 把片段交給地端 AI（運算中心 Gateway）依資料回答、附出處。
產品範圍見根目錄《工具間助理企劃書.md》；**實作進度與接手說明見 docs/ASSISTANT_HANDOFF.md（內部交接文件，未收錄）**。

## 目前狀態（V1-S1～S3，2026-11-24）

後端核心、S3 對話紀錄與 compose／Nginx／中央 IAM 接線已完成並部署；公司環境已驗證登入。S2 對話頁 `/widget`、首頁右下角浮動視窗、系統卡片與維護灰化已完成、測過並推送（`b487438`），待公司環境部署驗證。「有幫助／沒幫助」回饋還沒做。**首頁 iframe 與 `/api/chat` 還沒在公司環境對真實 IAM／RAG／Gateway 驗證**。

| 路徑 | 說明 |
| --- | --- |
| `GET /health` | 不需登入，Docker healthcheck 用 |
| `GET /`、`GET /widget` | 對話頁：`/` 登入後轉到 `/widget`；沒登入導去登入，沒有使用角色 403。支援 `?theme=light\|dark`（之後首頁嵌入時帶入主題） |
| `GET /login`、`/auth/callback`、`/logout`、`/portal` | 中央 IAM 登入契約（PKCE），只留 `assistant:user`／`assistant:admin` 角色 |
| `GET /api/status` | 畫面用：哪些功能可用（不含任何設定值） |
| `GET /api/conversations`、`GET /api/conversations/{id}` | 只列出／讀取登入者本人的對話；別人的 id 與不存在的 id 都回 404 |
| `DELETE /api/conversations/{id}`、`DELETE /api/conversations` | 刪除本人的單一／全部對話 |
| `POST /api/chat` | 收 `{question, conversation_id?, deep?}`；SSE 第一個事件回 conversation id，再串流 `progress`、`state`、`notice`、`citations`、`delta`、`reasoning`（只有 `deep: true`）、`done`、`error` |

## 程式結構

```text
assistant-system/backend/
├── config.py          環境變數（見 .env.example）
├── session_auth.py    HMAC 簽章 session cookie（名稱 assistant_session，獨一無二）
├── auth_routes.py     登入契約
├── rag_client.py      向中央 IAM 換身分斷言 → RAG POST /v1/me/query（失敗一律 RagUnavailable，訊息可直接顯示）
├── llm_client.py      Gateway POST /v2/chat/completions 串流；快答送 reasoning_effort="none"；思考與回答分開
├── answering.py       一次提問的流程與四種狀態（grounded／partial／general／not_found／unavailable）
├── database.py        PostgreSQL 連線池與 transaction
├── conversation_store.py  本人對話、訊息、無內容稽核與過期清除
├── retention.py       啟動後與每小時執行 90 天保留政策
├── routes_chat.py     /api/chat、/api/status、對話查詢與刪除 API
├── main.py            lifespan、安全標頭（只允許自己與中央 IAM 首頁的來源放進 iframe）、/ 與 /widget
└── static/
    ├── widget.html    對話頁（CSP 不允許內嵌程式與樣式，全部放在 widget/）
    └── widget/        app.js 主流程、render.js 一則回答、md-dom.js（Markdown→DOM）、markdown.js／math.js／format.js／stream.js 純函式、icons.js（圖示）、api.js、dom.js、widget.css、mark.svg（品牌標誌）
```

前端是純 ES module，不用建置工具；更新後要重建映像（`up -d --build assistant-system`）。模型回的是 Markdown，由自己寫的小型剖析器顯示（沒有外部程式庫）：連結與圖片不能點、HTML 當文字、數學式只整理成好讀的文字。純函式（串流解析、回答分塊、Markdown 剖析、數學式整理）由 `tests/test_widget.py`、`tests/test_widget_markdown.py` 用 Node 實跑；程式不能用 `innerHTML`／`eval`，也不能把對話放進瀏覽器儲存，測試會擋。

首頁浮動視窗的外框在 `central-iam/iam/assistant_widget.py` 與 `central-iam/static/assistant-widget.*`。只有具有 `assistant:user`／`assistant:admin` 的使用者會看到入口；展開時才載入跨 port 的 `/widget`，縮小或關閉不會重建 iframe。中央首頁的瀏覽器儲存只記視窗是展開、縮小或關閉，不含任何對話；父子頁面只用 `postMessage` 同步深淺色與收起動作，不傳問題或回答。中央 IAM 的維護模式開啟時，非管理者只會看到灰色入口並連到維護說明。

資料庫結構由 `migrations/`、`sql/` 與 `scripts/migrate.sh` 管理，schema 為 `assistant`、服務帳號為 `assistant_svc`。思考事件沒有資料庫欄位，也不會寫進稽核或日誌；資料庫總覽另對標題、訊息內容與出處整欄遮罩。

## 助理代送與導覽

- 送出預覽可選填一個建議部門。選項來自中央 IAM 的部門樹，包含上層部門。員工按確認後，助理以部門 ID 查回完整路徑，交給 TODO 寫在卡片內容的「建議詢問的部門」，供管理部轉介；**不會建立或貼標籤**（標籤由管理部自己管理）。助理代送沒有每日送出次數上限。
- 開啟管理頁的「送出紀錄」時，助理向 TODO 查詢該頁的卡片狀態。確認刪卡後保留原送出紀錄，並顯示「TODO 卡片已刪除」。暫時連不上或查無該代送編號時沿用原紀錄。
- 「管理」與「回到助理」沿用目前分頁。從首頁浮動助理進管理時，目前分頁會顯示完整管理頁。

## 測試

```bash
cd assistant-system
ASSISTANT_TEST_HOST=127.0.0.1 \
ASSISTANT_TEST_PORT='<臨時資料庫對外埠>' \
ASSISTANT_TEST_PASSWORD='<臨時測試資料庫密碼>' \
python -m pytest tests -q
```

S3 測試必須連獨立的臨時 PostgreSQL 16，並由真正的 migration 建表；不要連或改動開發者既有的 PostgreSQL 容器。只把中央 IAM、RAG、運算中心三個外部服務的網路換成假的（`httpx.MockTransport`），其餘函式、路由與資料庫都是真的。需要 Python 3.10 以上與 `requirements.txt` 的套件（開發機可用 `mk-dashboard-system/.venv`）。

## 設計重點

- **權限只在 RAG 判斷**：助理不做任何權限判斷、不快取知識內容。範圍 ＝ 提問者權限 ∩ 助理被允許的範圍（RAG 的「對系統開放」）。
- RAG 要有同一把金鑰：`RAG_ASSISTANT_SYSTEM_KEY`（rag-system）＝ `ASSISTANT_RAG_SYSTEM_KEY`（本服務）；RAG 的系統名稱與中央 IAM client_id 都是 `assistant`。
- 知識庫文字一律放在 `<資料>` 區塊並要求模型不執行其中的指令；資料裡夾帶的假結束標籤會被換成全形。
- 「查不到」的門檻（`ASSISTANT_RAG_MIN_SCORE`）留空，要用真實問題回放校準後才設（企劃書 V1-S5-02）。
- 查知識庫前先清掉只是在發問的字眼（「請問」「什麼是」「…是什麼／是誰／是在幹嘛的／的意思／嗎」；`answering.clean_retrieval_query`）：RAG 的關鍵字比對會把問句黏在名稱上，名稱本身反而切不出來。模型看到的仍是原問題。
- 出處卡片只突顯回答真的引用到的；RAG 查到但沒引用的收進「另外查到、回答沒有用到的資料」。
