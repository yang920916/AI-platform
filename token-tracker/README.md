# token-tracker（額度監控）

工具間的子系統：同仁連結自己的 **Codex** 與 **Claude** 帳號，在同一個頁面看到每個帳號「**5 小時**」與「**每週（所有模型）**」兩個額度還剩多少、什麼時候重設；管理者看全公司總覽；快用完時收到站內提醒。

產品範圍見根目錄《額度監控子系統企劃書v2.md》（V2，簡稱「額度監控」；V1 的企劃書在 Git 歷史）。目前進度與已知限制見 docs/HANDOFF.md（內部交接文件，未收錄） 的 `token-tracker` 小節；部署、備份還原、資安檢查見 [OPERATIONS.md](OPERATIONS.md)。

## 它怎麼運作

```
使用者電腦                                     公司 VM（Docker）
┌──────────────────────────────┐              ┌───────────────────────────────┐
│ Codex／Claude 的登入（只在這裡）│              │ token-tracker  (FastAPI, :8010)│
│        │                      │   額度數字    │   登入：central-iam（OIDC）     │
│ token_tracker_agent.py  ──────┼──────────────▶  /api/agent/report（連結碼驗證）│
│  查 OpenAI／Anthropic 的額度   │  （只有兩個    │   快照 → Postgres token_tracker │
│                               │  百分比與時間） │   提醒 → central-iam 通知中心  │
└──────────────────────────────┘              └───────────────────────────────┘
```

- **供應商的登入憑證永遠留在使用者自己的電腦**，本系統不保存、也拿不到。回報程式只把兩個額度的已用百分比與重設時間、方案、遮罩後的帳號識別（例如 `ch***@gmail.com`）送到伺服器。
- 回報程式用「**連結碼**」證明自己是哪個帳號的回報程式：只在建立（或更換）時顯示一次，資料庫只存 SHA-256 雜湊；它只能送這一個帳號的額度數字，不能登入網站、不能讀任何資料。
- 這是企劃書 10.2 第 1 題的**備案**（使用者電腦上的小程式回報）；預設的「伺服器代為授權」要先由 V1-S1 在公司 VM 驗證，見 HANDOFF 的說明。兩者共用同一套快照、狀態、提醒、總覽與稽核。

## 歷史與每日用量

額度一重設，上一個週期的數字就消失了，所以系統在重設之前存下來：

- **每個週期結束前最後的用量**（5 小時、每週各一筆）。重設時間到了卻沒有新回報（電腦關機），由系統補存並標示「推估」。
- **每日用量**（台北時間的日期）：每週額度當天增加了多少個百分點、5 小時額度當天最高到多少 %、用了幾個週期、當天回報程式有回報的時數。
- 帳號卡片的「歷史」看自己的；管理者在總覽的「歷史」可以看任何帳號。只存百分比與時間，保留 365 天（`TOKEN_TRACKER_HISTORY_DAYS`），帳號斷開、停用或失去角色時一併刪除。
- 數字只計回報程式有回報的時段，所以是「至少」用了這麼多；上線之前的歷史補不回來。

## 使用者怎麼連結帳號

網頁「我的帳號 → 連結帳號」：選供應商、取個名字，畫面會給兩行指令（macOS／Linux 與 Windows 各一版），貼到「已登入該帳號」的那台電腦的終端機執行即可：

```bash
curl -fsSO http://<公司主機>:8010/agent/token_tracker_agent.py
TOKEN_TRACKER_TOKEN='tt_…' python3 token_tracker_agent.py --server http://<公司主機>:8010 --provider codex
```

- 需要 Python 3.9 以上（macOS 內建就有），不需要安裝任何套件。
- 一個帳號對應一個登入資料夾：多個帳號要分開資料夾登入，用 `--dir` 指定（Codex 的 `CODEX_HOME`、Claude 的 `CLAUDE_CONFIG_DIR`）。macOS 上非預設資料夾的 Claude 要再加 `--keychain-service`。資料夾要先建好（`mkdir -p ~/.codex-名稱`），再 `CODEX_HOME=~/.codex-名稱 codex login`。
- **不知道這台電腦有哪些帳號、哪個資料夾是哪個帳號：** 執行 `python3 token_tracker_agent.py --list`（只在本機列出，不連網、不印憑證），每個資料夾會列出遮罩後的信箱、方案與「識別碼」；**識別碼相同就是同一個帳號**。回報時每一行輸出也會寫出讀的是哪個資料夾與帳號；被擋下（重複）時程式會立刻結束並說明，不會默默等待。
- 已經連結過同一種帳號時，網頁的連結畫面會**先要求填登入資料夾**（或明確勾選預設資料夾），沒填之前不產生指令，避免漏了 `--dir` 又讀到已經連結過的帳號。
- 登入新帳號時，瀏覽器若還登入著別的帳號，授權頁會自動沿用，登入進來的仍是舊帳號：改用無痕視窗，或先登出；登入後用 `--list` 比對識別碼確認。
- 想先看它會送出什麼：加 `--print-payload`（只印出、不送出）。只回報一次（交給排程）：加 `--once`。
- 回報程式不會改寫你的登入資料；登入過期時卡片會顯示原因，用該帳號開一次 Codex／Claude 即可恢復。
- **不想一直開著自己的電腦：** 可以放在公司 VM 上常駐，全程只用 SSH 命令列（`agent/vm/install.sh` 一行安裝成服務，並附「登入保活」：登入快到期才用 CLI 送一則最小訊息讓它自己更新）。注意憑證會放在 VM 上，取捨與步驟見 [OPERATIONS.md](OPERATIONS.md) 第 8 節。
- **供應商限流（HTTP 429）：** 程式會先等 10 分鐘，連續被限流就加倍（最長 1 小時），**重新啟動程式也會遵守**（它只在 `~/.cache/token-tracker-agent/` 記一個「下次最早可以查詢的時間」，不含任何憑證）。同一個登入上如果還有別的工具（CodexBar、用量小工具、自己寫的腳本）也在查額度，會共用同一個限流額度——被限流時先關掉它們，不要反覆重新啟動回報程式。真的要立刻重試才加 `--ignore-backoff`。每一輪對供應商只查 1 次（帳號身分 6 小時才重查一次）。

## 目錄

| 路徑 | 說明 |
|---|---|
| `backend/` | FastAPI：`main.py`（入口與安全標頭）、`session_auth.py`／`auth_routes.py`（central-iam 登入與本地簽章 session）、`routes_accounts.py`（成員）、`routes_admin.py`（管理者）、`routes_agent.py`（回報程式）、`accounts.py`（帳號與連結碼）、`reports.py`（收下回報、重複偵測）、`status.py`（即時／參考值／無法取得）、`alerts.py`／`iam_notify.py`（提醒）、`iam_directory.py`／`maintenance.py`（失去角色後清除、久未回報、稽核清理）、`audit_log.py`、`history.py`（重設前存檔與每日用量）、`doctor.py`（上線前自我檢查：`python -m backend.doctor`） |
| `backend/static/` | 前端（純 ES module，沒有任何外部資源；CSP 不允許行內腳本與樣式） |
| `agent/token_tracker_agent.py` | 使用者電腦上的回報程式（只用標準函式庫，Python 3.9+），由伺服器的 `/agent/token_tracker_agent.py` 提供下載 |
| `agent/vm/` | 放在 VM 上常駐用：`install.sh`（安裝成 systemd 使用者服務，不能用 systemd 時改手動模式）、`token_tracker_keepalive.py`（登入保活）、三個 systemd 單元檔；測試在 `tests/test_vm_keepalive.py`（不需要資料庫） |
| `migrations/`、`sql/`、`scripts/` | 獨立的 migration 管線（比照 mk-dashboard）：`migrate.sh` 建 schema、應用程式帳號 `token_tracker_svc`、套用 migration 並重新授權（`sql/grants.sql`，備份還原後也靠它修好權限）；`scrub_restored.sh` 把還原到測試環境的連結碼全部作廢；`start_proto_db.sh` 起臨時 Postgres 供開發與測試 |
| `tests/` | pytest，連真實 Postgres，用真正的 migration 與最小權限帳號 |

## 開發與測試

```bash
# 1. 起臨時 Postgres（跑真正的 migration 管線；不碰 compose 的 postgres，用 55434 埠）
sh token-tracker/scripts/start_proto_db.sh          # 結束時會印出兩組暫時密碼

# 2. 整合測試（TOKEN_TRACKER_TEST_PASSWORD 是上面印出的管理密碼）
cd token-tracker
TOKEN_TRACKER_TEST_PORT=55434 TOKEN_TRACKER_TEST_PASSWORD=<管理密碼> python -m pytest tests

# 3. 本機啟動（登入走中央 IAM；本機沒接上時，用 backend/session_auth.py 的 sign_data() 簽一個測試 cookie）
DB_PORT=55434 DB_PASSWORD=<應用程式密碼> TOKEN_TRACKER_GATEWAY_SECRET=<隨意長字串> \
  python -m uvicorn backend.main:app --port 8010

# 4. 收掉臨時資料庫
docker rm -f tt-proto-pg
```

中央 IAM 端的整合測試在 `tests/run_tests.py::test_token_tracker_client`。

## 設定

全部來自根目錄 `.env`（見根目錄 `.env.example` 的「額度監控」區塊與本資料夾的 `.env.example`）。必要的三個：`TOKEN_TRACKER_DB_PASSWORD`、`TOKEN_TRACKER_IAM_CLIENT_SECRET`（與 central-iam 同值）、`TOKEN_TRACKER_GATEWAY_SECRET`；強烈建議再加 `TOKEN_TRACKER_LINK_KEY`（連結碼的保管金鑰）。選填：`TOKEN_TRACKER_CONTACT`（使用說明顯示的聯絡窗口）、`TOKEN_TRACKER_HISTORY_DAYS`。沒設 `TOKEN_TRACKER_IAM_CLIENT_SECRET` 時無法登入，也不會送提醒或清除連結。

## 權限

| 功能 | `quota:user` | `quota:admin` |
|---|---|---|
| 連結、改名、換連結碼、斷開自己的帳號 | ✓ | ✓ |
| 查看自己帳號的額度、設定自己的提醒 | ✓ | ✓ |
| 全公司額度總覽、停用他人的連結、稽核紀錄 | — | ✓ |
| 查看任何人的登入憑證 | — | —（系統根本沒有） |

角色由中央 IAM 的帳號管理逐一授權，**批次匯入帳號不會自動核發**。沒有角色的人看不到入口，直接輸入網址也進不去。

## 安全設計

- 供應商憑證不進本系統；連結碼只存雜湊（設了 `TOKEN_TRACKER_LINK_KEY` 就是以這把只在伺服器環境設定的金鑰做 HMAC：資料庫或備份檔單獨外流、或還原到金鑰不同的測試環境，連結碼都驗證不過），資料庫總覽整欄遮罩（`link_token_hash`）。
- 稽核紀錄只能新增：應用程式資料庫帳號沒有 UPDATE／DELETE／TRUNCATE；超過一年由固定的 `purge_old_audit()`（無參數，無法被指示「全部刪掉」）清除。
- 寫入請求擋跨站（Origin）與超大內容；CSP 不允許行內腳本與樣式；回應不快取。
- 驗證錯誤不回傳請求內容；回報內容的文字欄位會去除控制字元。
- 登入之後的每個請求只驗自己簽的 cookie，不回頭問 central-iam；central-iam 故障時已登入的人照常使用。
- 容器：非 root、唯讀檔案系統、`cap_drop: ALL`、`no-new-privileges`。
