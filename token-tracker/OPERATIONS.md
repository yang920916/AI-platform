# 額度監控 維運手冊

給部署與維護的人看。產品說明見 [README.md](README.md)，目前進度與已知限制見 docs/HANDOFF.md（內部交接文件，未收錄） 的 `token-tracker` 小節。

## 1. 部署

根目錄 `.env` 要有（值都是長隨機值，彼此不同，產生：`openssl rand -hex 32`）：

| 變數 | 用途 |
|---|---|
| `TOKEN_TRACKER_DB_PASSWORD` | 資料庫帳號 `token_tracker_svc` 的密碼；沒設就略過 migration，服務連不上資料庫 |
| `TOKEN_TRACKER_IAM_CLIENT_SECRET` | 與 central-iam 同值：登入、站內提醒、對名單（失去角色就清除連結） |
| `TOKEN_TRACKER_GATEWAY_SECRET` | 簽章 session cookie；沒設每次重啟都要重新登入 |
| `TOKEN_TRACKER_LINK_KEY` | **連結碼的保管金鑰**（下面第 4 節）。沒設也能運作，但 doctor 會警告 |
| `TOKEN_TRACKER_CONTACT`（選填） | 使用說明裡「有問題請洽」顯示的聯絡窗口，例如 `管理部 分機 1234` |
| `TOKEN_TRACKER_HISTORY_DAYS`（選填） | 歷史與每日用量保留天數，預設 365 |
| `PLATFORM_TOKEN_TRACKER_PUBLIC_PORT`（選填） | 對外 port，預設 8010；用 Nginx 時是 8454 |

```bash
sudo docker compose up -d --build
sudo docker compose exec central-iam python admin_cli.py register-token-tracker
sudo docker compose exec token-tracker python -m backend.doctor
```

- 改 `.env` 之後要 `up -d`（不需要 `--build`）；改程式（含前端）一定要 `--build`。
- 前端與回報程式都打包在映像裡：更新後使用者要重新下載 `token_tracker_agent.py` 才會拿到新版回報程式。
- 員工電腦要連得到對外的 port（直連是 8010；用 Nginx 時安裝 `deploy/nginx/token-tracker.conf`，對外 8454），防火牆與 VPN 都要通：回報程式也走這個入口。
- **不要**在正式環境跑 `admin_cli.py bootstrap-demo`，也不要把本機的測試資料帶上去（doctor 會檢查）。

## 2. 上線前／每次部署後的自我檢查

```bash
sudo docker compose exec token-tracker python -m backend.doctor
```

檢查設定是否齊全、資料表是否到位、中央 IAM 憑證是否有效、有沒有管理者，以及**有沒有示範或測試帳號**（成員、持有角色的人、帳號名稱）。只讀取、不改任何資料，不會印出任何密鑰。有 FAIL 結束代碼是 1。`--json` 可以給腳本用。

## 3. 授權角色

批次匯入帳號**不會**自動核發額度監控的角色（個人使用資訊）。在中央 IAM「帳號管理」逐一授權，或用指令：

```bash
sudo docker compose exec central-iam python admin_cli.py grant 帳號 token-tracker quota:user
sudo docker compose exec central-iam python admin_cli.py grant 帳號 token-tracker quota:admin
```

授權後對方要重新登入。失去角色（或帳號停用）的成員，其連結與歷史會在 24 小時內由背景工作自動清除。

## 4. 連結碼的保管

連結碼只在建立（或更換）時顯示一次。資料庫只存它的雜湊：設定了 `TOKEN_TRACKER_LINK_KEY` 就是以這把金鑰做 HMAC（`v2$` 開頭），金鑰只在伺服器環境設定，不在資料庫、不在備份檔、不在程式庫。

- 先前沒有金鑰時連結的帳號，第一次回報時會自動升級成金鑰格式。
- **金鑰換掉＝所有連結碼失效**（使用者要在卡片按「更換連結碼」重新取得）。換金鑰前先通知大家。
- 資料庫或備份檔單獨外流，無法用來冒充任何回報程式。

## 5. 備份與還原

平台的每日備份（`pg_dump --no-owner --no-privileges` 整個 `platform` 資料庫）已經包含 `token_tracker` schema，不需要另外設定。備份檔裡**沒有**供應商憑證、沒有連結碼本身、沒有任何密鑰（演練時逐一檢查過）。

### 還原後要做的事

1. 還原備份（`database/scripts/restore.sh`）。
2. 重新執行 `docker compose up -d`（或單獨 `docker compose run --rm token-tracker-migrate`）：migrate 會重新授權應用程式帳號。**這一步必要**——備份用 `--no-privileges`，還原回來的資料表沒有授權，不做的話額度監控會整個讀不到（備份還原演練實際遇到過，已修正成每次 migrate 都重新授權）。

### 還原到「測試環境」

測試環境不應該收到正式帳號的回報，所以：

- 測試環境的 `.env` 用**另一把** `TOKEN_TRACKER_LINK_KEY`（或不設）：正式的連結碼因此驗證不過。
- 要更徹底（例如不小心用了同一把金鑰），對還原出來的資料庫執行：

```bash
PGHOST=… PGDATABASE=… PGUSER=app_admin PGPASSWORD=… sh token-tracker/scripts/scrub_restored.sh --yes
```

它把每個帳號的連結碼雜湊改成永遠對不上的值，並在稽核紀錄留一筆；帳號與歷史保留。**只能用在還原出來的測試資料庫，絕對不要對正式環境執行。**

### 備份還原演練結果（2026-11-24，臨時 Postgres）

| 項目 | 結果 |
|---|---|
| 備份內容 | 含 `period_history`、`daily_usage` 等全部資料表；不含連結碼本身、連結碼金鑰、session 金鑰 |
| 還原到新資料庫 | 成功，資料完整 |
| 還原後直接使用 | **失敗**（`permission denied`）→ 已修正：`sql/grants.sql` 每次 migrate 都重新授權 |
| 修正後 | 應用程式帳號可讀寫；稽核紀錄只能新增、不能刪改；migration 追蹤表碰不到；清理函式可用 |
| 還原到測試環境，金鑰不同 | 正式連結碼一律 401 |
| 還原到測試環境，金鑰相同 | 連結碼有效（所以金鑰要不同）；執行 `scrub_restored.sh` 後 401；正式資料庫完全沒被動到 |

## 6. 資安檢查（V1-S5-03）

自動化（每次跑測試都會檢查）：

- **路由權限：** `tests/test_security_review.py` 用 FastAPI 的 OpenAPI 路由清單，逐一驗證每一支 API：沒登入 401、沒角色 403、成員打管理者的 API 403、回報程式的 API 不認登入 cookie。**新增路由沒有分類，測試會失敗**，逼開發的人當場決定誰可以打。已做突變檢查：故意加一條沒保護的路由，測試確實會抓到。
- 注入與 XSS：SQL 注入字串被當成一般文字存取與搜尋；名稱裡的 HTML 以 JSON 文字回傳，前端一律用 `textContent`（測試禁止 `innerHTML`、`eval`、行內事件與行內樣式）。
- session cookie：HttpOnly、SameSite=Lax；寫入請求擋跨站與超大內容；CSP 不允許行內腳本與樣式；每個回應（含錯誤）都有安全標頭且不快取。
- 錯誤不洩漏：內部錯誤只回一般訊息；驗證錯誤不回傳請求內容。
- 資料遮罩：資料庫總覽只遮罩 `link_token_hash` 一欄（用它真正的授權腳本驗證：開放 110 個欄位、遮罩 1 個，歷史資料表都讀得到，連結碼雜湊讀不到）。
- 稽核紀錄：應用程式帳號沒有修改與刪除權限。
- 靜態掃描：`bandit -r backend agent` 無警告；`pip-audit -r requirements.txt` 無已知漏洞（2026-11-24）。
- 容器：非 root、唯讀檔案系統、`cap_drop: ALL`、`no-new-privileges`。

需要人工確認（程式做不到）：HTTPS／加密傳輸是平台層級的決定（目前內網用 HTTP，連結碼與回報在內網明文傳送）；中央 IAM 的帳號停用流程是否通知管理部。

## 7. 常見問題

- **其他管理員看不到我連結的帳號**：不是「只有自己看得到」。有 `quota:admin` 的人，在「全公司總覽」分頁看得到**所有人**連結的帳號（包含其他管理者連結的）；「我的帳號」分頁才是只列自己連結的，一般成員之間互相看不到。管理者登入後預設直接進「全公司總覽」。如果對方的畫面上沒有「全公司總覽」分頁，代表他在中央 IAM 沒有 `quota:admin`（只有 `quota:user`，或是授權後還沒重新登入）：用 `admin_cli.py grant 帳號 token-tracker quota:admin` 授權，然後請他**登出再登入**（角色是登入當下寫進去的）。
- **登入閒置過期**（卡片顯示「登入已過期」）：正常現象，Codex／Claude 約 8 小時閒置就過期，用該帳號實際送出一則訊息就恢復；超過 24 小時沒恢復才會通知使用者。
- **429 限流**：同一個登入上所有查詢者共用額度（CodexBar、用量小工具、回報程式…），先關掉其他的，不要反覆重啟回報程式。
- **第二個帳號被擋（重複）**：回報程式要用 `--dir` 指定另一個帳號的登入資料夾；`python3 token_tracker_agent.py --list` 列出本機的登入資料夾與識別碼。
- 回報程式不更新或改寫使用者的登入；唯一寫在使用者電腦上的是 `~/.cache/token-tracker-agent/` 裡「限流等待到什麼時候」的小檔案。放在 VM 上時，登入由另一支「保活程式」更新，見下一節。

## 8. 把回報程式放在 VM 上常駐（只用命令列）

回報程式平常跑在使用者自己的電腦上，電腦關機、闔上就沒有回報（卡片顯示「參考值」）。要改成放在公司 VM 上常駐，全程只需要 SSH 終端機，不需要畫面或瀏覽器（拿連結碼與授權登入各用一次你自己電腦的瀏覽器）。檔案在 `agent/vm/`。

**先知道三件事**

- **供應商登入會放在 VM 上。** 原本設計是「憑證只留在使用者自己的電腦」；放到 VM 後，在 VM 上有 root 的人都讀得到那個帳號的登入。只適合你自己的帳號、而且你接受這點；不建議讓每位同仁都把帳號登入在 VM 上。要不依賴任何電腦，正解是 V1-S3「伺服器定時查詢＋憑證加密保管」（要先做 V1-S1 的條款與資安評估，是新功能，要升版）。
- **不要把你電腦上的 `auth.json`、`.credentials.json`、鑰匙圈內容複製到 VM。** 要在 VM 上獨立登入一次；兩邊共用同一組登入，其中一邊更新（換發新的 refresh token）後，另一邊的登入可能就失效。
- **VM 上沒有人用 CLI，登入閒置約 8 小時就會過期**（卡片顯示「登入已過期」）。所以安裝腳本預設會一起裝「登入保活」（`agent/vm/token_tracker_keepalive.py`）：每 15 分鐘讀一次本機登入檔（不連網、不耗額度），**只在快到期（剩不到 20 分鐘）或已過期時**，才用該帳號的 CLI 送一則最小的訊息（Claude 用 haiku，Codex 用唯讀沙盒、在暫時資料夾、不留紀錄），讓 CLI 自己更新登入。每次真的送出都會用掉極少量額度，並讓 5 小時視窗開始計時；一天大約 3 次。

**步驟（都在 VM 的 SSH 終端機執行；用要持有登入的那個一般帳號直接 SSH 登入，不要用 root、也不要先 `sudo su` 切過來）**

1. 確認 VM 有 Python 3.9 以上、`git`，以及要追蹤的那種 CLI（依各自官方文件安裝）：`python3 --version`、`claude --version` 或 `codex --version`。VM 要連得到 OpenAI／Anthropic 的網站，連不到的話之後會顯示「查詢失敗」。
2. 在 VM 上登入該帳號（沒有瀏覽器的登入方式：終端機會印出網址，在你電腦的瀏覽器開啟、授權後把畫面上的代碼貼回終端機）：
   ```bash
   claude auth login        # 或：claude 進去後輸入 /login，完成後 /exit
   codex login --device-auth
   ```
   Codex 的 Team 工作區要先由 Owner 開「裝置代碼驗證」，否則這裡會被擋（見下面「常見狀況」）。
   第二個以上的帳號要用另一個資料夾（資料夾要先建好）：`mkdir -p ~/.claude-work && CLAUDE_CONFIG_DIR=~/.claude-work claude`、`mkdir -p ~/.codex-work && CODEX_HOME=~/.codex-work codex login --device-auth`。
3. 到專案資料夾更新到最新，確認 VM 看得到的登入：
   ```bash
   cd <VM 上的專案資料夾> && git pull
   python3 token-tracker/agent/token_tracker_agent.py --list
   ```
4. 在你電腦的瀏覽器開額度監控網頁，替這個帳號取得連結碼：**已經用電腦連結過的帳號，在「我的帳號」那張卡片右下角按「更多 ▾」→「更換連結碼」→ 確認「更換」**（電腦上那支回報程式會自己結束，不會兩邊搶著回報；不要新增一個重複的帳號，會被擋成 409）；還沒連結過的才用「連結帳號」。畫面會跳出兩行指令（`curl …` 與 `TOKEN_TRACKER_TOKEN='tt_…' python3 …`），按「複製」整段複製就好，不用自己挑；連結碼只顯示一次，**再按一次「更換連結碼」，前一組就失效**。
5. 在 VM 上安裝（`--server` 照網頁指令裡的網址抄；VM 本機也可以用 `http://127.0.0.1:8010`。`--label` 是這個帳號在 VM 上的名稱，一個帳號一個）：
   ```bash
   cd <VM 上的專案資料夾>/token-tracker/agent/vm
   bash install.sh --label claude-main --provider claude --server http://127.0.0.1:8010
   bash install.sh --label codex-work --provider codex --dir ~/.codex-work --server http://127.0.0.1:8010
   ```
   腳本會問連結碼（輸入時不顯示）：**把網頁的兩行指令整段貼上就可以**，它會自己挑出 `tt_` 開頭那一串（只貼那一串也行）。也可以用環境變數帶進來：`TOKEN_TRACKER_TOKEN='tt_…' bash install.sh …`（會留在 shell 歷史裡）。要用 `bash` 執行，不是 `sh`。連結碼只存進 `~/.config/token-tracker-agent/<label>.token`（權限 600）；systemd 單元檔與行程列表裡都沒有它。腳本會安裝成 systemd **使用者**服務（不需要 root）；這個登入階段用不了 systemd 時，自動改成手動模式（寫好兩支包裝腳本，印出 `nohup` 與 `crontab` 兩行讓你自己貼）。
6. 讓服務在你登出 SSH 後繼續跑（需要 sudo，**只做一次**；腳本發現還沒開會提醒）：
   ```bash
   sudo loginctl enable-linger $USER
   ```
7. 確認：
   ```bash
   systemctl --user status token-tracker-agent@claude-main
   journalctl --user -u token-tracker-agent@claude-main -n 30 --no-pager
   systemctl --user list-timers 'token-tracker-keepalive@*'
   python3 ~/token-tracker-agent/token_tracker_keepalive.py --provider claude --dry-run
   ```
   網頁上該帳號的卡片幾分鐘內會變成「即時」。

**更新程式**：VM 上 `git pull`，再重跑一次 `install.sh`（同樣的 `--label`、`--provider`、`--server`、`--dir`）；被問連結碼時**直接按 Enter＝沿用原本的**。**換連結碼**：網頁按「更多 ▾」→「更換連結碼」，重跑 `install.sh`，被問連結碼時貼上新的。

**移除**（以 `claude-main` 為例；先在網頁「斷開」或改回電腦連結）：
```bash
systemctl --user disable --now token-tracker-agent@claude-main token-tracker-keepalive@claude-main.timer
rm ~/.config/token-tracker-agent/claude-main.env ~/.config/token-tracker-agent/claude-main.token
```
要把 VM 上的登入一併清掉，再在該帳號的 CLI 執行登出（Claude：`/logout`；Codex：`codex logout`）。

**常見狀況**

| 看到 | 怎麼辦 |
|---|---|
| 卡片「登入已過期」一直不恢復 | `journalctl --user -u token-tracker-keepalive@<label> -n 20 --no-pager` 看保活為什麼失敗：多半是登入已被撤銷或 refresh token 失效，在 VM 上重新登入（步驟 2）即可，不用重跑安裝 |
| 保活說「找不到 claude／codex 指令」 | 安裝時的 `PATH` 沒有它：確認 `command -v claude`，修好後重跑 `install.sh`（會把當下的 `PATH` 存進設定檔） |
| `systemctl --user` 說連不上 bus | 你是 `sudo su` 或 `su` 切過來的：改成直接用該帳號 SSH 登入；或用手動模式 |
| 回報程式結束、沒有再啟動（日誌寫「連結碼無效，或這個連結已被更換、斷開或停用」） | 結束代碼 2＝連結被斷開／更換／重複，要人處理：多半是貼到舊的連結碼（每按一次「更換連結碼」前一組就失效）。網頁重新「更換連結碼」，重跑 `install.sh` 貼上新的。想先看完整原因（`journalctl` 會截斷）：`python3 ~/token-tracker-agent/token_tracker_agent.py --server <網址> --provider claude --token-file ~/.config/token-tracker-agent/<label>.token --once` |
| Codex 登入頁說「請聯絡你的工作空間管理員以啟用裝置代碼驗證」 | Team 工作區預設不開「裝置代碼登入」，沒有畫面的 VM 靠它登入：由工作區的 **Owner** 到 chatgpt.com/admin/permissions → Permissions & roles → Codex Local，打開裝置代碼驗證（兩個帳號在不同工作區就各開一次），再重跑 `codex login --device-auth`。沒有管理員權限時可改用 SSH 轉發（`ssh -L 1455:localhost:1455 <帳號>@<VM>`，在那條連線裡執行 `codex login`，網址在你電腦的瀏覽器開）；這個做法官方文件沒寫，沒實測過 |
| 日誌寫「這個連結原本綁定的是另一個供應商帳號」（422，程式結束） | VM 上登入的帳號跟這張卡片追蹤的不是同一個。**卡片名稱可能跟信箱名稱對不上**（實際遇過「Codex acct1」卡片追蹤的是 md02 信箱），別用名稱判斷：卡片副標題最後有「識別碼 xxxxxx」（管理者總覽也有），跟 `python3 token_tracker_agent.py --list` 印出的識別碼前 6 碼相同＝同一個帳號（Claude 的識別碼要第一次回報後才有，`--list` 看不到）；或在 VM 跑 `python3 token_tracker_agent.py --provider codex --dir <資料夾> --print-payload`（只查一次、不送出），拿「每週重設時間」跟卡片比。對錯卡片按了「更換連結碼」不會壞，那張卡片在原電腦的回報會停，補回去再按一次「更換連結碼」即可 |
| `~/.local/bin/codex`「沒有此一檔案或目錄」 | **不要把 `~/.codex` 改名或搬走**：Codex 獨立安裝版的程式本體就在 `~/.codex` 裡，`~/.local/bin/codex` 只是指向它的捷徑，搬走捷徑就失效（登入資料夾裡的 `auth.json` 沒事）。要用另一個登入資料夾，一律用 `CODEX_HOME=<新資料夾> codex login …` 重新登入。已經搬了：重跑 `curl -fsSL https://chatgpt.com/codex/install.sh \| sh` 重建 |
| 保活每 15 分鐘就送一次訊息 | 不會：登入還有 20 分鐘以上就什麼都不做；快到期的那一小段才會送，通常一天約 3 次。想調整：`--keepalive-args "--margin-minutes 10"`、`"--claude-model sonnet"` |
