# 行銷課專案管理平台（MK_Dashboard）維運手冊

給負責部署、維護與擴充這個系統的人看。使用者怎麼用，看「使用說明」頁（網址 `/help`，需要登入；畫面上沒有放入口，需要時把連結給使用者）；系統做什麼、為什麼這樣設計，看 [README.md](README.md) 與根目錄《MK_Dashboard子系統企劃書.md》。

## 1. 環境與流程

| 環境 | 在哪裡 | 用途 |
| --- | --- | --- |
| 測試 | 開發機（Mac）：`scripts/start_proto_db.sh` 起臨時 Postgres＋本機服務 | 寫程式、跑測試、驗證備份。沒有獨立的測試伺服器 |
| 正式 | 公司 VM（`/srv/enterprise-ai-platform`，分支 `main`） | 使用者實際使用。由負責上線的人手動部署 |

沒有獨立測試機，所以「上線前的把關」靠下面兩件事：**開發機的完整測試全過**，以及**用正式環境的備份在開發機演練還原**（見 §5）。

一次變更的流程：

1. 在開發機改程式（規範見 `AGENTS.md`：直接在 `main` 上改、只做 fast-forward 推送、不 force push；commit 訊息用 conventional commits）。
2. 開發機驗證（§2 的檢查清單）。
3. 提交並推送到 GitHub。
4. 在 VM 部署（§3）。
5. 部署後在 VM 跑自我檢查（§4）。

## 2. 發版前檢查清單（開發機）

- [ ] 起臨時資料庫並跑全部測試，必須全過：

```bash
cd mk-dashboard-system && sh scripts/start_proto_db.sh
```

```bash
MK_DASHBOARD_TEST_PORT=55433 MK_DASHBOARD_TEST_PASSWORD=<管理密碼> .venv/bin/python -m pytest tests
```

（密碼是 `start_proto_db.sh` 結束時印出的暫時值。）

- [ ] 有動 central-iam、compose 或登入相關程式時，另外跑 IAM 合約測試：`tests/run_tests.py` 的 `test_mk_dashboard_client()`（做法見 `docs/HANDOFF.md`「測試」）。
- [ ] 資安掃描沒有新問題：

```bash
.venv/bin/bandit -q -r backend -ll
```

```bash
.venv/bin/pip-audit -r requirements.txt
```

兩個都不該有輸出（bandit 沒有中等以上的問題、pip-audit 回報「No known vulnerabilities found」）。

- [ ] 新增了 migration：檔名四位數前綴不重複、**不要改已經套用過的檔案**（`migrate.sh` 會用 checksum 擋下），新資料表要在 migration 裡明確 `GRANT`。
- [ ] 新增了 API：測試裡的「每一支 API 都要登入／要有角色／管理 API 要拒絕一般成員」會自動涵蓋，不用另外加；但要補這支 API 自己的行為測試。
- [ ] 說明有變就改：`/help`（`backend/static/help.html`）、README、企劃書。`test_help_describes_the_real_behaviour` 會擋下「說明書提到的按鈕畫面上已經找不到」。
- [ ] 刪除本機臨時資料庫：`docker rm -f mkd-proto-pg`。

## 3. 部署與升級（VM）

第一次部署的完整步驟在 [README.md](README.md)〈部署到公司 VM〉。之後每次升級：

1. **先備份**（升級有 migration、或要匯入資料時尤其要）：

```bash
sh mk-dashboard-system/scripts/backup.sh
```

2. 拉程式、重建、啟動（migration 會自動套用）：

```bash
git pull && sudo docker compose up -d --build
```

3. 有動到 central-iam（例如卡片名稱、標籤、角色）的版本，之後再執行一次註冊，讓 IAM 資料庫裡的系統名稱同步（可重複執行）：

```bash
sudo docker compose exec central-iam python admin_cli.py register-mk-dashboard
```

4. 跑自我檢查（§4）。

### 設定一覽（根目錄 `.env`）

| 變數 | 必填 | 預設 | 說明 |
| --- | --- | --- | --- |
| `MK_DASHBOARD_DB_PASSWORD` | 是 | — | 應用程式資料庫帳號 `mk_dashboard_svc` 的密碼；沒設時 migration 會略過、服務 unhealthy |
| `MK_DASHBOARD_IAM_CLIENT_SECRET` | 是 | — | OAuth client secret；central-iam 與服務要是同一個值 |
| `MK_DASHBOARD_GATEWAY_SECRET` | 強烈建議 | 每次啟動隨機 | 簽 session cookie；沒設的話服務一重啟所有人都要重新登入 |
| `PLATFORM_MK_DASHBOARD_PUBLIC_PORT` | 是 | 8008 | 使用者實際連的 port（有 Nginx 是 8452） |
| `MK_DASHBOARD_REMINDERS_ENABLED` | 否 | `true` | 每日提醒開關；**匯入正式資料前先設 `false`** |
| `MK_DASHBOARD_REMINDER_TIME` | 否 | `08:30` | 每日提醒的送出時間 |
| `MK_DASHBOARD_REMINDER_DAYS` | 否 | `1,2,3,4,5` | 哪幾天送（1 週一…7 週日），不處理國定假日 |
| `MK_DASHBOARD_REMINDER_CATCHUP_UNTIL` | 否 | `12:00` | 補送的最後期限 |
| `MK_DASHBOARD_TIMEZONE` | 否 | `Asia/Taipei` | 「今天」的時區（星星、提醒） |
| `SESSION_HOURS` | 否 | `8` | 登入有效時數 |
| `PLATFORM_COOKIE_SECURE` | 否 | `false` | 走 HTTPS 時設 `true`（cookie 帶 Secure、回應帶 HSTS） |

### 回復（上線後發現有問題）

- **程式有問題**：用 `git revert` 把有問題的 commit 還原後推送，再部署一次（不要 force push）。要先止血，可以先停掉服務：`sudo docker compose stop mk-dashboard-system`，其他系統不受影響。
- **migration 只增不減**：回復程式不會「倒退」資料庫結構，新增的資料表與欄位留著不會造成問題。
- **資料被弄壞**：用升級前的備份還原（§5）。

## 4. 部署後自我檢查

```bash
sudo docker compose exec mk-dashboard-system python -m backend.doctor
```

一項一項檢查並用 ✓／⚠／✗ 標示（有任何 ✗ 時結束代碼是 1），不會修改資料、也不會印出密碼：

- **設定**：簽章金鑰、中央 IAM 憑證有沒有補齊、cookie 是否帶 Secure、前端檔案是否齊全。
- **資料庫**：連得上、應用程式帳號是最小權限（不是超級使用者、不能改結構、不能修改或刪除操作紀錄）、資料表是不是最新、各項筆數。
- **中央 IAM**：連得上、憑證正確、有幾位帳號有 MK_Dashboard 角色（還沒有任何主管會提醒）。
- **每日提醒**：開關、時間、最近一次執行的結果與失敗原因。

## 5. 備份與還原

| 層級 | 做法 | 還原範圍 |
| --- | --- | --- |
| 平台 | 每天自動整座資料庫備份一次，保留 14 天，放在 `postgres/backups/`（見 `database/README.md`） | 整庫，連其他系統一起退回去 |
| MK_Dashboard 自己 | `scripts/backup.sh`（手動；升級前、匯入前、改大量資料前） | 只還原 MK_Dashboard，不影響其他系統 |

備份：

```bash
sh mk-dashboard-system/scripts/backup.sh
```

檔案在 `postgres/backups/mk-dashboard/mk_dashboard_<UTC 時間>.dump`（權限 600，不進 Git，保留最近 30 份，同一秒內的兩份備份不會互相覆蓋）。

還原（**會取代 MK_Dashboard 目前所有資料**）：

```bash
sh mk-dashboard-system/scripts/restore.sh postgres/backups/mk-dashboard/mk_dashboard_<時間>.dump
```

流程：檢查備份檔 → 要你輸入 `RESTORE` 確認 → 停服務 → **先把現況另存一份**（`…_before-restore.dump`，還原錯了可以回去）→ 在**單一交易**裡整個 schema 砍掉重建並灌回備份（任何一步失敗就整個回復，現有資料原封不動）→ 重跑 migration（補上備份之後才新增的結構、重設應用程式帳號權限）→ 啟動服務。非互動環境最後加 `--yes`。

**備份檔含真實資料而且沒有加密**，也只在同一台機器上：定期把 `postgres/backups/` 複製到別的地方（外接硬碟或公司備份伺服器），否則防不了整台機器損壞。這一步目前沒有自動化。

### 還原演練（建議每月一次，大升級前也做）

在**開發機**驗證一份備份真的能還原，完全不碰正式環境：

1. 把 VM 上最新的備份複製到開發機。
2. 執行：

```bash
sh mk-dashboard-system/scripts/verify_backup.sh <備份檔.dump>
```

它會起一個臨時資料庫、用跟正式環境同一支的 migration 建好結構、還原備份，檢查各項筆數、結構版本是否與程式一致、有沒有孤兒任務、應用程式帳號的權限（不能刪除操作紀錄），印出「這份備份可以還原」就是通過，並把臨時容器刪掉。驗證完請刪除開發機上的備份複本。

演練紀錄（2026-11-04，開發機，用匯入的範例資料）：資料被刪光、整個 schema 被刪掉兩種災難，還原後系統回傳的整份資料與災難前**逐位元組相同**（含版本號、最後修改時間與操作紀錄）；還原舊備份後 migration 會自動補上新結構；取消、無效備份檔都不會動到資料；備份保留份數正確。演練過程發現並修掉兩個問題：（1）同一秒內的備份會互相覆蓋；（2）還原不會清掉備份之後才新增的資料表。

## 6. 排查

| 症狀 | 先看 | 處理 |
| --- | --- | --- |
| `/portal` 沒有卡片 | 你的帳號有沒有 `MK_Dashboard:user` 或 `:admin`（連最高管理者也不例外） | `admin_cli.py grant <帳號> mk-dashboard MK_Dashboard:admin`，或到「帳號管理 → 指派權限」；批次匯入的帳號不會自動有 |
| 登入後出現「無法向中央 IAM 換取登入憑證」 | `doctor` 的「中央 IAM」項目 | `.env` 的 `MK_DASHBOARD_IAM_CLIENT_SECRET` 要與註冊時一致；改過 `.env` 要 `docker compose up -d`（容器的環境變數只在建立時帶入），再跑 `register-mk-dashboard` |
| 登入時 IAM 說 redirect_uri 不對 | `PLATFORM_MK_DASHBOARD_PUBLIC_PORT` 與使用者網址的 port；central-iam 的 `IAM_KNOWN_ORIGINS` 有沒有使用者輸入的網址 | 修正後執行 `register-mk-dashboard`（或 `sync-redirect-uris`） |
| 服務一重啟大家都被登出 | 啟動 log 有沒有「沒有設定 MK_DASHBOARD_GATEWAY_SECRET」 | 在 `.env` 設一個固定的長隨機值 |
| 儲存時出現「沒有權限」 | 該使用者是不是任務負責人／專案負責人；角色剛調整的話要重新登入 | 權限規則見 README；角色變更要重新登入才生效 |
| 儲存被擋下、訊息提到衝突 | 這是正常的多人保護 | 使用者在衝突視窗選「放棄」或「覆蓋」 |
| 每日提醒沒送 | 後台「每日提醒」與 `doctor` 的最後兩項 | 開關、IAM 憑證、時間／星期、收件人帳號是否存在（失敗原因會顯示）；補送期限過了就不補 |
| 資料庫連不上 | `sudo docker compose logs mk-dashboard-migrate`、`doctor` | `MK_DASHBOARD_DB_PASSWORD` 沒設或與資料庫裡的不一致：設好後 `docker compose up -d` 會重新建立／更新帳號密碼 |
| 容器一直 unhealthy | `sudo docker compose logs --tail 50 mk-dashboard-system` | 啟動 log 的「警告」行會直接說缺什麼設定 |
| 匯入失敗 | 畫面上的訊息會指出是哪一筆（例如「任務第 12 筆」） | 修正檔案後重新預覽；失敗不會寫入任何資料 |

## 7. 資安現況

已做（有測試把關，見 `tests/test_security.py`）：

- 每一支 API 都要登入、要有 MK_Dashboard 角色，管理 API 要主管；權限在伺服器逐筆檢查，不靠畫面隱藏按鈕。新增 API 忘了加登入檢查，測試會立刻失敗。
- 跨網站寫入防護（`Origin` 要與網站主機一致）、寫入請求必須標明大小並有上限。
- 內容安全政策：腳本只允許自己的檔案、不允許行內腳本與外部網址；`X-Frame-Options: DENY`、`nosniff`、`Permissions-Policy`、`Cross-Origin-*`；頁面與資料一律 `no-store`；走 HTTPS 時加 HSTS。
- cookie：`HttpOnly`、`SameSite=Lax`、走 HTTPS 時加 `Secure`；登入後要回的頁面只接受本站首頁加查詢參數（防 open redirect）。
- 資料庫：應用程式帳號是最小權限（不是超級使用者、不能改結構、不能讀 migration 紀錄、不能修改或刪除操作紀錄）；SQL 一律用參數（動態欄位名稱只來自固定對照表）；單次查詢有時間上限。
- 容器：非 root 執行、唯讀檔案系統（只有 `/tmp` 可寫）、不給任何 Linux capability、不能提權。
- 錯誤回應不洩漏堆疊、SQL 或連線資訊；啟動 log 與自我檢查不印密碼。
- 掃描：bandit（中等以上問題 0 個）、pip-audit（無已知弱點）、前端沒有行內腳本與 `eval`。第三方函式庫 pptxgenjs 3.12.0 放在自己的伺服器（`static/vendor/`），不連外部網路。

沒有做，或屬於平台層級、要知道的限制：

- **傳輸沒有加密**：工具間目前是純 HTTP 內網（`PLATFORM_COOKIE_SECURE=false`），帳號登入與資料在內網以明文傳輸。要加密需要憑證與 Nginx 改成 HTTPS（平台層級的決定）；改了之後把 `PLATFORM_COOKIE_SECURE` 設成 `true` 即可（cookie 帶 Secure、回應帶 HSTS）。
- **session 沒有伺服器端撤銷**：登入後系統自己簽 cookie（平台統一做法，登入後不再問中央 IAM），中央 IAM 停用帳號或調整角色，要等對方重新登入或 session 到期（預設 8 小時）才生效。
- **同一台主機不同 port 的系統會互相收到對方的 cookie**（cookie 以主機為範圍、不分 port）；我們的 cookie 是 `HttpOnly` 且簽章金鑰獨一無二，別的系統偽造不了，但惡意的同主機服務可以重播。
- **沒有流量限制**：沒有針對這個系統的連線速率限制（登入頁的限流在 Nginx 層，見 `deploy/nginx/rate-limit.conf`）。
- **備份未加密**：只有檔案權限 600，沒有加密；放到外部時要保管好。
- 公司沒有額外的資安標準（已向使用者確認）；若日後有，再對照補強。

## 8. 擴充：新增功能怎麼做

使用者說過：**頁面功能之後還會隨時新增，製作前要先做需求訪談。**

1. 需求訪談 → 更新《MK_Dashboard子系統企劃書.md》（只寫產品層級：做什麼、誰能用、怎麼運作、風險、分期、驗證）。
2. 寫程式：依功能拆檔（`NEW_SUBSYSTEM_GUIDE.md` §6）；資料只透過 migration 改結構；寫入一律走 `backend/changes/`（權限、衝突偵測、操作紀錄都在那裡，不要繞過）。
3. 測試連真實 Postgres，不要在測試裡重寫邏輯。
4. 更新 `/help`、README、`docs/HANDOFF.md`。
5. 回到 §2 的檢查清單。

## 9. 聯絡窗口

使用者表示窗口等系統完成後再指定，目前**尚未指定**：

| 窗口 | 負責內容 | 負責人 |
| --- | --- | --- |
| 日常維護 | 部署、備份、版本更新 | （待指定） |
| 異常通報 | 系統出問題時通知誰、誰處理 | （待指定） |
| 新功能需求 | 收需求、安排訪談 | （待指定） |

使用者看到的說明（`/help`）目前寫「先問主管；系統本身的問題請洽工具間首頁列出的管理部支援窗口」，指定窗口後再改成實際名單。
