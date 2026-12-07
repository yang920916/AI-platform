# 行銷課專案管理平台 MK_Dashboard（mk-dashboard-system）

行銷及設計部門追蹤參展活動與課程專案的共用平台：專案時間軸、任務進度、人力／職掌配置、提前完成星星，並可匯出 PPTX。資料放在共用 PostgreSQL，全部門看到同一份；登入與權限完全交給中央 IAM。

產品範圍見根目錄《MK_Dashboard子系統企劃書.md》。**第一～四期已完成**（2026-11-04；第四期的「指定聯絡窗口」要等你指定）。部署、備份還原、排查與資安現況見 [OPERATIONS.md](OPERATIONS.md)；使用者的說明在系統裡的「使用說明」（`/help`）。

## 現在有什麼（第一期）

- 原型的全部功能，外觀不變：年度時間軸（2026 Q4－2027 Q2，可依公司、優先等級、月份、人員篩選）、專案與行程、任務雷達與進度更新、缺漏提醒、人力／職掌參考（圓餅圖）、星星排行、PPTX 匯出、後台設定。
- 資料從各人瀏覽器改為存在伺服器；畫面開啟時整份載入，修改後立即儲存，所有人重新整理就看到同一份。
- 中央 IAM 登入，兩個角色與權限（下表）。
- **專案負責人**：主管可為每個專案指定一位，他可以管理該專案的任務與行程。
- **匯入／匯出**（只有主管）：預覽、人員帳號對照、取代式匯入。
- 資料庫放在共用的 `platform` 資料庫、自己的 `mk_dashboard` schema，「資料庫總覽」看得到。

**第二期（多人同步與操作紀錄）**

- **自動更新**：畫面每 20 秒向伺服器問一次「資料修訂號」（只問一個數字），有人改了資料就重新載入。你正在編輯（開著視窗、或任務面板裡有還沒儲存的內容）時**不會硬蓋掉**，改成跳出「有人更新了資料」的提示，由你決定要不要更新。
- **衝突提示**：每筆專案、任務、人力配置都有版本號。儲存時附上載入時的版本號，別人在這之間改過（或刪掉）就**整批不儲存**，跳出視窗列出是哪些資料、誰在什麼時候改了什麼、你自己改了什麼，由你二選一：「放棄我的修改，載入最新內容」或「用我的版本覆蓋」（別人的修改仍留在操作紀錄裡）。不會悄悄蓋掉別人的修改，也不會讓別人刪掉的資料悄悄復活。
- **操作紀錄**（只有主管，左側「操作紀錄」）：每次新增、修改、刪除都記錄誰、何時、對什麼、改了哪些欄位，**含修改前與修改後的內容**；可依資料類型、專案與關鍵字搜尋，由新到舊分頁。匯入只記一筆摘要（前後各項筆數）。
- **最後修改者與時間**：任務面板與專案卡片都顯示。
- 紀錄**不能修改或刪除**：應用程式的資料庫帳號只有新增與讀取的權限；唯一的刪除管道是資料庫函式 `purge_audit_log()`，只刪除超過一年的紀錄（保留期限寫死在函式裡，呼叫端不能縮短），由服務每天自動呼叫。

### 權限

角色由中央 IAM 的「帳號管理」指派：`MK_Dashboard:user`（成員）、`MK_Dashboard:admin`（主管）。**批次匯入帳號不會自動核發**（部門專用，要逐一授權）；沒有任何一個角色的人看不到入口。

| 功能 | 成員 | 專案負責人（成員身分） | 主管 |
|---|---|---|---|
| 查看全部專案、任務、時間軸、團隊（成員、工作配置、星星排行） | ✓ | ✓ | ✓ |
| 更新自己任務的狀態、進度、目前重點 | ✓ | ✓ | ✓ |
| 管理自己專案內的任務與行程（新增、分派、修改、刪除） | — | ✓ | ✓ |
| 新增、修改、刪除專案；設定專案負責人 | — | — | ✓ |
| 成員與技能（成員主檔）、工作配置、匯入／匯出、操作紀錄、每日提醒狀態 | — | — | ✓ |

**權限在伺服器逐筆檢查**（`backend/change_service.py`），畫面上隱藏按鈕只是讓介面乾淨。一次請求的所有變更在同一個交易裡，任何一筆被拒絕，整批都不會儲存。

## 設計重點

- **登入只依賴「登入當下」**：比照其他子系統，登入後系統自己簽 session cookie（HMAC），之後每個請求只驗這個 cookie，不再問中央 IAM（`NEW_SUBSYSTEM_GUIDE.md` §3）。因此中央 IAM 調整某人的角色後，**對方要重新登入（或 session 到期，預設 8 小時）才會生效**。
- **成員主檔**：每位成員有姓名、綽號、公司帳號與技能（技能就是既有的「角色」，任務的負責角色）。畫面名稱（`people.display_name`）= 有綽號用綽號，沒有就用姓名，由資料表的檢查條件守住。後端 `member` 變更是「整個成員」一筆（姓名、綽號、帳號、技能清單）；任務只能指派給有該技能的成員（`changes/tasks.py`，新增、改負責人或改角色時檢查；匯入的舊資料不受影響）；拿掉成員的技能時，他在該技能下的任務自動改為未指派並留下操作紀錄；`role` 變更新增 `delete`（還有任務使用的角色不能刪）。預設技能清單在 `backend/skills.py`，與 migration 0004 一致（有測試把關）。
- **員工身分以中央 IAM 為主人**：本系統只存帳號（`people.username`）與在畫面上顯示的名稱，不存密碼或人事資料。新增成員時（後台設定 › 成員主檔），主管從「有 MK_Dashboard 角色的帳號」挑選（呼叫 IAM 的 `/api/client-users`）；IAM 連不上時仍可手動輸入工號，不影響其他功能。
- **畫面資料的形狀沿用原型**（用名稱互相參照），伺服器負責對回 id：`GET /api/state` 回傳整份資料；前端照舊直接改本機陣列後呼叫 `save()`，`save()` 比對上次伺服器給的版本，送出一批變更到 `POST /api/changes`，成功後以伺服器回傳的最新資料取代本機資料。
- **星星由伺服器計算**：任務在截止日前由「非已完成」變成「已完成」才加 5 顆；畫面送來的星星數一律不採用（匯入資料例外，只有主管能匯入）。「今天」以 `MK_DASHBOARD_TIMEZONE`（預設 Asia/Taipei）計算。
- **資料庫**：專用帳號 `mk_dashboard_svc` 只能讀寫 `mk_dashboard` schema，不能改結構；每張表都有 `version`、`updated_at`、`updated_by`（第二期的衝突檢查與操作紀錄使用）。欄位名稱刻意避開資料庫總覽的敏感字詞，才不會被誤遮罩。
- **獨立的 migration 管線**（比照 rag-system／db-overview-system）：`scripts/migrate.sh`，追蹤表 `mk_dashboard.schema_migrations`，不碰共用的 `public.schema_migrations`；出錯只會擋住 MK_Dashboard 自己。`MK_DASHBOARD_DB_PASSWORD` 沒設時會略過，不擋其他系統的部署。
- **前端沒有內嵌腳本**：CSP 是 `script-src 'self'`（樣式允許行內 `style` 屬性，因為進度條寬度、人員代表色這類動態值需要）；PPTX 的 pptxgenjs 放在 `backend/static/vendor/`，不連外部 CDN。
- 跨網站寫入防護：寫入類 API 要求 `Origin`（有帶時）與網站自己的主機一致；請求大小有上限。
- **衝突偵測在伺服器**（`backend/changes/`）：變更帶 `baseVersion`；版本對不上、或資料已被刪除就記成衝突，處理完整批才一起回報（HTTP 409，附 `conflicts` 清單），交易整批 rollback。`force` 只略過版本檢查，**權限檢查照舊**。沒帶 `baseVersion` 的變更（新增的資料、舊的呼叫端）不檢查。
- **操作紀錄與資料變更在同一個交易**：變更失敗、被拒絕或發生衝突，都不會留下紀錄；沒有任何差異的儲存也不記、不加修訂號。
- **維護工作**（`backend/maintenance.py`）：服務啟動時開一條背景執行緒，每 6 小時清除超過一年的操作紀錄，用資料庫諮詢鎖避免多個實例重複做；失敗只記 log，不影響服務。第三期的每日提醒會接在同一個地方。

**第三期（每日提醒）**

- **每天早上 8:30**（預設週一到週五），每位有事項的人收到**一則**工具間站內通知（不寄信），整理成：已逾期、今天到期、卡關、3 天內到期。每項任務只出現一次，歸在最緊急的原因底下；已完成的不提醒；逾期與卡關的任務在處理完成前每天都會出現，不設「卡關多久」的門檻。
- **收件人**是任務負責人與專案負責人，每人只收到與自己有關的事項（專案負責人會看到專案裡別人的任務，並標出負責人或「未指派」）；沒有事項的人不會收到。沒有負責人、專案也沒有負責人的任務，沒有收件人。
- **點進通知回到系統**：只有一項任務時開到那項任務（`/?task=…`），多項時開到「只看需處理項目」（`/?attention=1`）。登入逾時也不會迷路：未登入開啟連結時，登入完成後會回到同一個地方（`next` 只接受本站首頁加查詢參數，不會被拿來導向別的網站）。
- **送不出去會重試，不會遺漏也不會重複**：中央 IAM 暫時連不上時，依 5、10、15…分鐘（最多 30 分鐘）重試，服務重啟後接著送，補送到 12:00；超過就放棄、記成失敗。收件人不存在或憑證錯誤這類「重試也沒用」的錯誤立刻記成失敗。每則通知用固定的 `external_ref`（日期＋帳號），就算重送，中央 IAM 也只會更新同一則。
- **服務晚起來也會補**：8:30 之後、12:00 之前才啟動，會立刻補送當天的；超過 12:00 當天就不補了。
- **主管的後台**（後台設定 → 每日提醒）：**預覽**今天會寄給誰、寄什麼（不寄出）、**寄一則測試通知給自己**（部署後確認 MK_Dashboard → 通知中心的路通不通）。畫面上**不顯示**開關與時間這類伺服器設定（維運人員看 `python -m backend.doctor`），只有上一次有人沒送成功時才會出現失敗的人與原因。提醒只由伺服器自動送出，後台不能手動寄給別人。
- 提醒失敗或中央 IAM 掛掉，**不影響**專案與任務的任何操作（跨系統呼叫只當加分功能）。

### 每日提醒的設定（根目錄 `.env`，都有預設值，不設也能用）

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `MK_DASHBOARD_REMINDERS_ENABLED` | `true` | 設成 `false` 暫停提醒 |
| `MK_DASHBOARD_REMINDER_TIME` | `08:30` | 每天送出的時間（HH:MM，依 `MK_DASHBOARD_TIMEZONE`，預設 Asia/Taipei） |
| `MK_DASHBOARD_REMINDER_DAYS` | `1,2,3,4,5` | 哪幾天送：1（週一）到 7（週日）；**不處理國定假日** |
| `MK_DASHBOARD_REMINDER_CATCHUP_UNTIL` | `12:00` | 補送的最後期限 |

需要 `MK_DASHBOARD_IAM_CLIENT_SECRET`（登入已經在用）；沒有設定時不會送，後台會顯示「尚未設定中央 IAM 憑證」。

### 日期同步到行事曆（工具間首頁的「行程總覽」）

任務截止日、專案的開始／結束／交付日、專案行程，會自動出現在**相關成員**的中央 IAM 行事曆，工具間首頁的「今日事項」、月曆與「行程總覽」看得到，點下去回到這裡那一筆。不用另外操作。

| 日期 | 給誰 | 顯示 |
| --- | --- | --- |
| 任務截止日 | 任務負責人、專案負責人 | 【行銷】任務名稱（專案名稱）；任務完成就標成完成 |
| 專案開始日、結束日、交付日 | 專案負責人、有任務在這個專案的負責人 | 【行銷】專案名稱 開始／結束／交付（同一天的併成一則） |
| 專案行程 | 同上 | 【行銷】09:30 行程名稱（專案名稱） |

- 專案日期與行程只是資訊、不是待辦，**日期一過就標成完成**（不會在首頁變成「已逾期」）。
- 行事曆只顯示、不另外提醒：任務到期已經有上面的每日提醒（中央 IAM `CALENDAR_SYNC_NO_REMINDER_CLIENTS`）。
- 背景每 10 秒看資料有沒有變動、有才整批對帳，每 10 分鐘無論有沒有變動也對帳一次；資料一被修改（修訂號加一）就會叫醒這個迴圈，稍等 2 秒讓交易提交後立刻對帳，所以通常 2～3 秒內就送出（別的行程寫入的，靠定時檢查接手）。中央 IAM 連不上只是這一輪失敗，專案與任務不受影響。
- 主管可在 `GET /api/admin/calendar-sync` 看狀態，`POST /api/admin/calendar-sync/run` 立刻對帳。
- 設定（都有預設值）：`MK_DASHBOARD_CALENDAR_SYNC_ENABLED=false` 關閉；`…_INTERVAL_SECONDS`（預設 10）、`…_FULL_SECONDS`（預設 600）。
- **設計決定（使用者沒有明確指定，要確認）**：①只給「與這個專案有關的人」，不是全部 MK 成員（全部成員都收的話，每個人的行事曆與通知都會被別人的專案塞滿）；②沒有負責人、也沒有任務負責人的專案日期不會出現在任何人的行事曆。

**第四期（營運：資安、備份還原、自我檢查、說明）**

- **資安檢查**：把「這個系統該守住的底線」寫成測試（`tests/test_security.py`）：每一支 API 都要登入、要有角色、管理 API 要拒絕一般成員（**新增 API 忘了加登入檢查，測試會立刻失敗**）、跨網站寫入、寫入必須標明大小、安全標頭與快取、頁面沒有行內腳本與外部資源、SQL 注入字串只當文字、錯誤回應不洩漏內部資訊、cookie 旗標、資料庫帳號的最小權限。另外跑過 bandit 與 pip-audit（沒有問題）；容器改成非 root、唯讀檔案系統、不給任何 capability。完整現況（含沒做的與平台層級的限制）見 [OPERATIONS.md](OPERATIONS.md) §7。
- **只備份／還原 MK_Dashboard**：`scripts/backup.sh` 與 `scripts/restore.sh`，只動 `mk_dashboard` schema，不影響其他系統；還原會先把現況另存一份、在單一交易裡整個取代，失敗就整個回復。
- **還原演練**：`scripts/verify_backup.sh <備份檔>` 在開發機起臨時資料庫，把正式環境的備份還原進去並檢查（筆數、結構版本、權限），完全不碰正式環境。演練在開發機實際做過（資料刪光、整個 schema 被刪掉都能還原成逐位元組相同的狀態），並因此修掉兩個問題，過程記在維運手冊。
- **自我檢查**：`docker compose exec mk-dashboard-system python -m backend.doctor`，檢查設定、資料庫權限與結構、中央 IAM 連線與憑證、每日提醒狀態，不修改資料、不印密碼。
- **使用說明**：`/help`（需要登入；畫面上沒有放入口，需要時直接給使用者連結），依身分說明各項功能與常見問題；有測試把關說明裡提到的按鈕與行為跟程式一致。
- **維運手冊**：[OPERATIONS.md](OPERATIONS.md)：環境與發版流程、檢查清單、升級與回復、設定一覽、排查表、資安現況、擴充方式、聯絡窗口。

## 介面設計（UX 改版，第五期）

2026-11-05 依使用回饋整個重做了前端的架構與呈現（視覺風格沿用兩套配色）。後端 API 與資料規則沒有改，只新增「個人偏好設定」。

- **導覽依「現在要做什麼」排列**：工作台、任務、專案、時間軸、團隊；主管多一個「管理」群組（成員與技能、操作紀錄、資料與提醒）；左下是偏好設定與使用者選單。手機改成底部導覽。
- **打開就是工作台**：成員先看「我的待辦」（逾期 → 卡關 → 今天 → 7 天內 → 之後），主管與專案負責人先看「全課需處理」與專案健康度。預設首頁可以在偏好設定改。
- **編輯都在右側抽屜**（任務、專案、行程），列表留在背景；欄位錯誤顯示在欄位下面；沒儲存就關閉會先問；Ctrl／⌘ + Enter 儲存。刪除、衝突這類「要先決定」的事才用置中視窗。
- **常用操作不用開面板**：列表與工作台可以勾選完成、行內改狀態、當場指派負責人；看板拖曳換狀態；改完有「復原」。
- **網址就是狀態**：`#/tasks?scope=mine&status=doing&d=task:<編號>`，篩選、分頁籤、開著的抽屜都在網址裡，可收藏、可傳給同事、重新整理不會跑掉。通知帶的舊網址（`/?task=`、`/?attention=1`）仍有效。
- **快捷操作**（說明與偏好設定頁都把 **Mac 與 Windows 兩種按鍵並排列出**，只有 ⌘／Ctrl、⇧／Shift、return／Enter 的寫法不同；畫面上的小提示依你正在用的電腦顯示）：Ctrl／⌘ + K 指令面板（搜尋任務、專案、成員，或輸入指令）、`N` 新增任務、`G` 然後 `T`／`P`… 前往、`J／K／Enter／X` 在列表上操作、`V` 切換列表與看板、`?` 看完整清單。
- **偏好設定存在帳號上**（`mk_dashboard.user_preferences`，換電腦也一樣）：配色、版面密度、側欄、預設首頁、任務頁預設檢視／範圍／分組／隱藏已完成、鍵盤快捷鍵、每日提醒開關。可存哪些項目與值由 `backend/preferences.py` 的白名單把關；偏好是個人資料，不寫操作紀錄、不增加資料修訂號。每日提醒關掉只影響自己（`reminders/digest.py` 收件人會排除）。
- **資料整理**：把原本分散的「人」整理成「團隊」一頁（成員與工作量、工作配置）；公司、優先等級、專案負責人、交付日改成專案抽屜裡同一組欄位；每日提醒與備份匯入從藏在視窗底部移到「管理 › 資料與提醒」。
- **星星獎勵（提前完成任務 +5 顆星）都看得到**：側欄有獨立的「星星排行」（我的星星與名次、全課累計、排行榜、最近獲得星星、怎麼獲得）；工作台上方有一張星星卡（成員看自己的，主管看全課）；任務列、看板卡片、工作台與任務面板上，得到星星的任務會顯示 ★ 數字；成員卡片也顯示累積的星星；完成時還有「提前完成！已獲得 5 顆星 ★」提示。星星一律由伺服器計算（`changes/tasks.py`），前端的 `STAR_POINTS` 與它有測試對齊。
- 前端仍然是不需要建置的靜態檔（沒有框架、沒有外部資源）；CSP 不允許內嵌腳本，所以事件一律用事件委派（`data-act`／`delegate()`）。

## 資料匯入與匯出（只有主管）

畫面：時間軸頁底部「資料備份與匯入（主管）」。

- **匯出資料備份**：下載 JSON（`format: marketing-dashboard`，版本 18），含專案、任務、角色（技能）、人員、**人員帳號對照（`usernames`，包含還沒有技能的成員）**、**姓名（`fullNames`，原型的名稱視為綽號）**與**工作配置（`responsibilities`）**。匯入時一定補齊預設的九個技能。
- **匯入資料備份**：選檔案後先**預覽**（伺服器真的跑一遍再還原，不寫入）：顯示各項筆數，以及哪些人員還沒有對應的公司帳號。在畫面補填帳號、按「重新檢查」，確認後才**取代**現有的全部資料（同一個交易，任何一筆有問題就整批不寫入）。
- 沒有對應帳號的人不會被建立，他們負責的任務與專案改為「未指派」。
- 同時接受原型的備份檔（版本 17：用名稱互相參照、沒有帳號、沒有工作配置）。**原型的備份不含「工作配置比例」**，要匯入的話，請在檔案裡加上 `responsibilities`（格式同匯出）。
- 原型內建的範例資料不是正式資料，不要匯入；正式系統從乾淨的資料庫開始（`NEW_SUBSYSTEM_GUIDE.md` §4）。
- 匯入前先匯出一份備份存檔；匯入前後也可以用 `scripts/backup.sh` 備份整個 MK_Dashboard（見下方〈第四期〉）。平台另外每天備份整座資料庫（保留 14 天，只能整庫還原）。

## 本機開發與測試

需要 Docker 與 Python 3.11。

```bash
cd mk-dashboard-system
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
sh scripts/start_proto_db.sh        # 臨時 Postgres（55433 埠），跑真正的 migration 管線；結束時印出暫時密碼
```

跑整合測試（158 項，連真正的 Postgres；用「真正的」bootstrap_roles.sql 與 migrations 在臨時 schema 建結構，再用最小權限帳號操作）：

```bash
MK_DASHBOARD_TEST_PORT=55433 MK_DASHBOARD_TEST_PASSWORD=<管理密碼> .venv/bin/python -m pytest tests
```

啟動服務：

```bash
DB_PORT=55433 DB_PASSWORD=<應用程式密碼> MK_DASHBOARD_GATEWAY_SECRET=<長隨機字串> \
    .venv/bin/python -m uvicorn backend.main:app --port 8008
```

登入要走中央 IAM；本機沒接上時，用 `backend/session_auth.py` 的 `sign_data()` 簽一個測試 session（`{"username": ..., "displayName": ..., "roles": ["MK_Dashboard:admin"], "exp": ...}`）放進瀏覽器的 `mk_dashboard_session` cookie。程式裡刻意沒有任何「略過登入」的開關。

跟中央 IAM 的合約（角色名稱、登入、卡片、帳號清單）由根目錄 `tests/run_tests.py` 的 `test_mk_dashboard_client()` 驗證。

收掉臨時資料庫：`docker rm -f mkd-proto-pg`。

## 接入方式（已完成）

- **中央 IAM**：client_id `mk-dashboard`，角色前綴 `MK_Dashboard`（`iam/roles.py` 的 `explicit_prefixes`），`/portal` 卡片只給有角色的人；`admin_cli.py register-mk-dashboard` 註冊 OAuth client。
- **compose**：`mk-dashboard-migrate`（migration）→ `mk-dashboard-system`（本體，埠 8008）；`db-overview-grants` 會等 `mk-dashboard-migrate` 跑完，新資料表才在資料庫總覽的權限同步範圍內。設定全部來自根目錄 `.env`，沒有自己的 `.env` 檔。
- **Nginx**：`deploy/nginx/mk-dashboard.conf` 的 8452 → 127.0.0.1:8008。
- **資料庫總覽**：`db-overview-system/backend/subsystems.py` 登記了 `mk_dashboard` 的名稱與說明，以及它的結構版本紀錄表。

## 部署到公司 VM

只能由能登入 VM 的人手動做（repo 不放 VM 位址與密碼）。以下假設 VM 上的專案在 `/srv/enterprise-ai-platform`、分支 `main`。

**1. 先備好根目錄 `.env`（不要貼在聊天或放進 Git）**——新增這幾個變數（範本在 `.env.example`），長隨機值可用 `openssl rand -base64 36` 產生：

| 變數 | 說明 |
| --- | --- |
| `MK_DASHBOARD_DB_PASSWORD` | 應用程式資料庫帳號密碼（長隨機值，不要跟其他資料庫密碼相同） |
| `MK_DASHBOARD_IAM_CLIENT_SECRET` | OAuth client secret（長隨機值） |
| `MK_DASHBOARD_GATEWAY_SECRET` | 簽 session cookie 用（至少 32 隨機位元組） |
| `PLATFORM_MK_DASHBOARD_PUBLIC_PORT` | 有裝 Nginx 時用 `8452`；沒有就維持 `8008` |

**2. 拉程式、重建、啟動**

```bash
cd /srv/enterprise-ai-platform
git pull
docker compose config --quiet          # 先確認設定沒問題
sudo docker compose up -d --build      # central-iam 會重建重啟，登入會中斷幾秒
```

**3. 向中央 IAM 註冊 client（只需一次）**

```bash
sudo docker compose exec central-iam python admin_cli.py register-mk-dashboard
```

redirect_uri 用 `IAM_KNOWN_ORIGINS` 與 `PLATFORM_MK_DASHBOARD_PUBLIC_PORT` 組出來；之後改 `.env` 的網址或埠，執行 `sync-redirect-uris` 即可。

**4. Nginx（有裝才需要）**：把 `deploy/nginx/mk-dashboard.conf` 放進 `/etc/nginx/`，`sudo nginx -t` 通過再 `sudo systemctl reload nginx`；並確認 VM 防火牆有放行 8452。

**5. 授權**：到中央平台「帳號管理 → 指派權限」，對行銷課成員核發 `MK_Dashboard:user`、對主管核發 `MK_Dashboard:admin`（員工帳號要先建立）。批次匯入帳號**不會**自動核發這兩個角色。

**6. 驗證**

```bash
sudo docker compose ps                  # mk-dashboard-system 要是 healthy
sudo docker compose logs mk-dashboard-migrate | tail -20
```

- 用有 `MK_Dashboard:admin` 的帳號登入 `/portal`，應該看得到「行銷課專案管理平台」卡片；沒有角色的帳號看不到，直接輸入網址也進不去。
- 用主管帳號進入系統，到「管理 › 成員與技能」新增成員（工號從清單挑選、勾選技能）；預設已有九個技能標籤。
- 用資料庫總覽登入，應該多了「行銷課專案管理平台」區塊。

**7. 匯入正式資料**：見上面〈資料匯入與匯出〉。

**8. 確認每日提醒**：用主管帳號到「後台設定 → 每日提醒」，按「寄測試通知給我」，到工具間通知中心應該看到一則（連結指到 MK_Dashboard）；按「預覽今天的提醒」確認收件人與內容合理。上線當天若服務在 8:30 之後才啟動，會立刻補送當天的提醒——**匯入正式資料前請先把 `MK_DASHBOARD_REMINDERS_ENABLED` 設成 `false`**，確認資料沒問題再打開，才不會用測試資料通知到同事。

**之後每次部署**：`git pull && docker compose up -d --build` 會自動重跑 migration（`0002`、`0003` 會在升級時自動套用，不影響既有資料；第三期也改了 central-iam，通知連結才會指到 MK_Dashboard，所以 central-iam 會一起重建，登入會中斷幾秒）與資料庫總覽的遮罩權限同步。**新增 migration 之後一定要走這個流程**。

**停用／回復**：`docker compose stop mk-dashboard-system` 即可停用（其他系統完全不受影響；central-iam 的改動只是新增）。要連資料庫物件一起移除：`DROP SCHEMA mk_dashboard CASCADE; DROP OWNED BY mk_dashboard_svc; DROP ROLE mk_dashboard_svc;`（專案資料會一併消失，先確認要不要保留）。

## 已知限制

- **衝突偵測是「同一筆資料」層級**：兩人改同一筆任務的不同欄位也算衝突（由使用者決定），不會自動合併。成員主檔與技能沒有版本號（只有主管能改，操作紀錄可追溯）。
- 自動更新是每 20 秒輪詢，不是即時推送；多人同時在線時，最多晚 20 秒看到別人的修改。
- 每日提醒**不處理國定假日**（只看星期）；提醒內容固定是「今天到期、3 天內到期、逾期、卡關」，沒有個人化開關；沒有另外通知主管。
- 提醒是站內通知，不寄信（寄信功能平台預設關閉，要等 IT 確認後再評估）。
- 備份檔只在同一台機器上、沒有加密，**複製到別處目前沒有自動化**（見維運手冊 §5）；單筆資料改錯由主管從操作紀錄查到原本的內容後手動改回。
- 傳輸目前是純 HTTP 內網（平台層級）；session 沒有伺服器端撤銷（角色調整要重新登入才生效）。

## 程式結構

```text
backend/
  main.py             入口、安全標頭（CSP）、跨網站寫入防護、頁面路由
  config.py           設定（環境變數）
  database.py         連線池、交易
  session_auth.py     session 簽章／驗證、角色檢查、提示頁
  auth_routes.py      /login、/auth/callback、/logout（OAuth2 + PKCE）
  errors.py           ApiError（給使用者看的錯誤）
  validators.py       輸入驗證與整理
  state_repo.py       讀取整份畫面資料（資料庫 id → 前端用的名稱，含版本號與最後修改資訊）
  changes/            套用變更：逐筆權限檢查、衝突偵測、操作紀錄（__init__ 調度；context 共用狀態；
                      roles／members／projects／tasks／profiles 各管一種資料；星星計算在 tasks）
  audit_log.py        操作紀錄的寫入、查詢、清除
  revision.py         資料修訂號（自動更新用）
  maintenance.py      背景維護（每分鐘看一次：每日提醒；每 6 小時清除舊紀錄）
  reminders/          每日提醒：digest（誰要提醒什麼、通知文字）、iam_notify（送進中央 IAM）、runner（領取、送出、重試、收尾）、admin（後台狀態／預覽／測試）
  import_service.py   匯出／匯入
  iam_directory.py    中央 IAM 帳號目錄（挑選人員用，非核心）
  routes_state.py     GET /api/state、GET /api/revision、POST /api/changes
  routes_admin.py     /api/admin/export、/import、/audit、/iam-users
  routes_reminders.py /api/admin/reminders（狀態）、/preview、/test
  preferences.py      個人偏好設定：允許的項目與值（白名單）、預設值、讀寫；routes_preferences.py 是 GET／PUT /api/preferences
  doctor.py           部署後自我檢查（python -m backend.doctor）
  routes_health.py    /livez、/health
  static/
    index.html        頁面標記
    help.html         使用說明（/help）
    css/              tokens（顏色、間距、兩套配色與密度）、shell（版面、側欄、抽屜、選單、提示）、components（按鈕、表單、標籤、任務列表、看板）、
                      pages（各頁專用樣式）、page.css／help.css（權限不足頁、說明頁）
    js/               theme-boot（開頁先套用配色，避免閃爍）、util、api、state（資料層、版本號與儲存，沿用）、permissions（誰能做什麼）、
                      model（需處理的原因、專案進度與健康度、人員顏色）、prefs（個人偏好設定）、ui（圖示、抽屜、選單、確認視窗、表單欄位）、
                      router（網址路由：#/tasks?scope=mine&d=task:編號）、shell（導覽、頂端列、新增選單）、
                      task-parts／task-drawer（任務列、看板卡片、行內改狀態與復原、任務抽屜）、project-drawer（專案與行程抽屜）、
                      view-home／view-tasks／view-projects／view-timeline／view-team／view-admin／view-settings（各頁）、
                      people（工作配置）、members（成員與技能）、audit（操作紀錄）、backup（匯入匯出）、reminders（每日提醒狀態）、
                      palette（Ctrl／⌘ K 指令面板）、shortcuts（鍵盤快捷鍵）、conflict（衝突提示）、sync（自動更新）、pptx、main（啟動，含通知連結）
    vendor/           pptxgenjs 3.12.0（MIT）
OPERATIONS.md             維運手冊（流程、檢查清單、備份還原、排查、資安、擴充、窗口）
sql/bootstrap_roles.sql   應用程式資料庫帳號（每次 migrate 都重跑，輪替密碼用）
migrations/               0001_init.sql、0002_audit_and_sync.sql（操作紀錄、修訂號、最後修改者名稱）、0003_reminders.sql（提醒執行紀錄與逐人送達狀態）、0004_member_master.sql（成員主檔：姓名、綽號、排列順序；預設九個技能）、0005_user_preferences.sql（個人偏好設定）
scripts/                  migrate.sh（migration 管線）、start_proto_db.sh（本機臨時資料庫）、backup.sh／restore.sh（只備份還原本系統）、verify_backup.sh（還原演練）
tests/                    整合測試（真實 Postgres，不重寫邏輯）
```

## 還沒做的事

- **指定聯絡窗口**（日常維護、異常通報、新功能需求）：等你指定，之後寫進維運手冊與使用說明。
- **備份複製到別處**（外接硬碟或公司備份伺服器）：需要你們決定放哪裡，目前沒有自動化。
- **傳輸加密（HTTPS）**：屬平台層級的決定，改了之後把 `PLATFORM_COOKIE_SECURE` 設成 `true`。
- 視需要：電子郵件通知（要等 IT 確認寄信）、更細的專案內權限。
