# 資料庫 Schema 說明

PostgreSQL 的正式 schema 與 migration 檔案。

```text
database/
  migrations/
    0001_init.sql   -- 初始 schema：iam + pii 兩個 schema
    0002_integrity_and_cleanup_indexes.sql -- 完整性限制與過期資料索引
    0020_calendar_related_content_and_notification_dismissal.sql -- 相關資訊與通知軟清除
  bootstrap/
    service_roles.sql -- 建立兩個 service role 並授予最小權限
  scripts/
    migrate.sh      -- 依版本套用 migration、檢查 checksum、更新權限
  README.md         -- 本檔案，完整欄位清單與用途說明
```

## 設計

- PostgreSQL 資料庫（例如 `platform`）裡用兩個 **schema** 分開存放不同系統的表：`iam`（central-iam）、`pii`（pii-system），互不干擾，未來合併查詢較方便。
- 每個 migration 檔案有編號、依序執行，不手動 `ALTER TABLE`，確保任何人在任何一台機器上重建資料庫，結構都一致。
- **`iam` schema 的時間欄位用 `BIGINT`（Unix epoch 秒數）不是 `TIMESTAMPTZ`，布林欄位（`active`、`success`）用 `INTEGER` 不是 `BOOLEAN`，`clients.redirect_uris` 用 `TEXT` 不是 `JSONB`**——這是刻意的選擇：central-iam/app.py 的 `utc_now()` 本來就回傳整數 epoch、`active`/`success` 本來就是 `0`/`1`、`redirect_uris` 本來就是 `json.dumps()` 字串。讓 schema 型別配合現有、已經跑得動的程式碼，而不是把驗證流程（登入、Session、OAuth 授權碼）這種容錯度低的邏輯整個改寫去配合「教科書式正確」的型別。
- **`pii` schema 同樣的原則，但型別是混合的**：`is_active` 用 `INTEGER`；`app_users.created_at`/`updated_at`、`app_sessions.revoked_at`/`created_at`、`audit_logs.timestamp` 用 `TEXT`（pii-system 的 `utc_now()` 回傳 ISO-8601 字串，跟 central-iam 的 `utc_now()` 回傳整數不同）；只有 `app_sessions.expires_at` 用 `BIGINT`，因為這個值會直接寫進 JWT 的 `exp` claim，依 JWT 規範必須是整數。

## 如何套用 migration

```bash
cp .env.example .env
# 修改三組密碼後：
docker compose run --rm migrate
```

一般執行 `docker compose up -d` 也會先等待 PostgreSQL 健康並自動執行 `migrate` service。`public.schema_migrations` 會記錄版本、檔名、SHA-256 checksum 與套用時間；已套用的檔案若被修改，啟動會失敗並要求檢查，不會默默繼續。

之後有新的 schema 變更，建立新的編號檔案（例如 `0003_xxx.sql`），不要回頭修改已經套用過的 migration。

本專案明確採用全新 PostgreSQL 資料庫，不搬移舊 SQLite 的帳號、Session、稽核或 PII 資料。

## 資料庫權限

- `app_admin`：只供 migration／維運使用，應用程式不得使用。
- `central_iam_svc`：只能對 `iam` schema 執行必要 DML，不能建立資料表，也不能讀取 `pii`。
- `pii_svc`：只能對 `pii` schema 執行必要 DML，不能建立資料表，也不能讀取 `iam`。

套用 migration 後可執行權限隔離測試：

```bash
python database/tests/test_service_roles.py
```

## 備份與還原

`docker compose up -d` 會啟動一個 `backup` service，用 `postgres` 帳號（`app_admin`）每天（預設 24 小時，`BACKUP_INTERVAL_SECONDS`）對整個 `platform` 資料庫執行一次 `pg_dump`，壓縮後存到 `./postgres/backups/`，檔名格式 `platform_<UTC 時間戳>.sql.gz`。超過保留天數（預設 14 天，`BACKUP_RETENTION_DAYS`）的舊備份會自動刪除。`postgres/backups/` 已加進 `.gitignore`，備份檔本身含有真實資料，不會進版本控制。

備份檔只留在同一台機器上（`./postgres/backups/`），只能防「資料庫壞掉、誤刪資料」，防不了「整台機器壞掉/遺失」。正式上線後建議額外把這個目錄定期同步到別的地方（外接硬碟、公司內部的備份伺服器都可以），這部分目前還沒做。

還原（會覆蓋掉 `platform` 資料庫目前的內容，執行前務必確認）：

```bash
docker compose run --rm backup sh /database/scripts/restore.sh /backups/platform_<時間戳>.sql.gz
```

還原前建議先把 `central-iam`、`pii-system`、`meeting-system` 停掉（`docker compose stop central-iam pii-system meeting-system`），避免還原過程中應用程式還在寫入資料。

---

## 完整欄位清單與用途說明

### `iam` schema（對應 central-iam）

#### `iam.users` — 中央帳號主表

| 欄位 | 型別 | 用途 |
|---|---|---|
| `id` | UUID PK | 帳號的不可變識別碼，其他表一律關聯此欄位，不使用 `username`（避免改帳號名稱時關聯斷掉） |
| `username` | TEXT UNIQUE | 登入用的帳號/員編，登入比對時統一轉小寫 |
| `display_name` | TEXT | 畫面上顯示的姓名，使用者可在「個人設定」自行修改 |
| `password_hash` | TEXT | scrypt 加鹽雜湊後的密碼，絕不存明文 |
| `active` | INTEGER（0/1） | 帳號啟用/停用開關，停用後登入、Session、OAuth 全部擋下來 |
| `avatar_filename` | TEXT（可空） | 上傳大頭照後的實際檔名，沒上傳則為 NULL，畫面改顯示姓名首字 |
| `email` | TEXT（可空） | 員工公司電子郵件；統一小寫、未刪除帳號間不可重複，由帳號建立或批次匯入寫入 |
| `email_updated_at` | BIGINT（可空） | 信箱最後異動時間（Unix epoch 秒數） |
| `email_updated_source` | TEXT（可空） | 信箱異動來源：批次匯入、建立帳號，或早期維護紀錄 |
| `theme_preference` | TEXT（可空） | 個人設定的介面主題（`light`／`dark`）；NULL 代表尚未設定，首次載入會沿用該瀏覽器既有偏好 |
| `created_at` | BIGINT | 帳號建立時間（Unix epoch 秒數） |

> 原本 SQLite 版本還有一個 `avatar_color` 欄位（大頭照底色），已確認整個程式碼從未讀取或更新它，屬於死欄位，遷移時已移除。

#### `iam.clients` — 已接入中央 IAM 的各系統

| 欄位 | 用途 |
|---|---|
| `client_id` PK | 各系統的唯一代號，OAuth 流程與角色指派都靠這個區分系統（`meeting-system`、`pii-system`、`central-iam` 自身…） |
| `client_secret_hash` | 該系統跟中央 IAM 換 Token 時用的密鑰（雜湊儲存） |
| `name` | 顯示用的系統名稱 |
| `redirect_uris`（TEXT，JSON 字串） | 允許回跳的網址白名單，防止 OAuth 授權碼被導到未授權網址 |
| `created_at` | 建立時間（Unix epoch 秒數） |

#### `iam.user_roles` — 誰在哪個系統擁有什麼角色

| 欄位 | 用途 |
|---|---|
| `user_id` | 對應 `iam.users.id` |
| `client_id` | 對應 `iam.clients.client_id`，決定角色歸屬哪個系統 |
| `role` | 實際權限字串，例如 `meeting:admin`、`pii:user`、`iam:super_admin` |

這張表是整個平台權限判斷的核心——會議系統的管理權、去識別化系統的權限、中央帳號管理三層角色，全部存在這一張表，只是 `client_id` 不同。

#### `iam.sessions` — 中央平台的登入狀態

| 欄位 | 用途 |
|---|---|
| `token_hash` PK | 瀏覽器 Cookie 裡 Session Token 的雜湊值（不存明文 Token，資料庫外洩也無法冒充登入） |
| `user_id` | 屬於哪個帳號 |
| `expires_at` | 過期時間（Unix epoch 秒數），超過就視為未登入 |
| `created_at` | 建立時間（Unix epoch 秒數），方便查「這裝置什麼時候登入的」 |

#### `iam.authorization_codes` — OAuth 授權碼（一次性、120 秒過期）

| 欄位 | 用途 |
|---|---|
| `code_hash` PK | 授權碼雜湊，用過一次就標記失效，防止重放攻擊 |
| `user_id`、`client_id` | 這個授權碼是「哪個人」要登入「哪個系統」 |
| `redirect_uri` | 換 Token 時要跟原始請求一致，防止授權碼被轉送到別的網址 |
| `scope` | 這次授權要求的資料範圍 |
| `nonce` | 防止重放攻擊的隨機值 |
| `code_challenge` | PKCE 驗證用，防止授權碼被中途攔截後冒用 |
| `expires_at`、`used_at` | 過期時間、是否已使用（Unix epoch 秒數，一次性保證） |

#### `iam.audit_logs` — 所有登入與管理操作的稽核紀錄

| 欄位 | 用途 |
|---|---|
| `id` | 流水號 |
| `created_at` | 事件發生時間（Unix epoch 秒數） |
| `event` | 事件類型（`login`、`admin_toggle_active`、`admin_grant_role`…） |
| `username`、`client_id` | 誰、對哪個系統做的 |
| `success`（INTEGER，0/1） | 成功或失敗 |
| `source_ip` | 來源 IP，方便異常登入追查 |
| `detail` | 額外說明文字（例如 `target=xxx role=xxx`） |

#### `iam.password_reset_tokens` — 忘記密碼的一次性連結

| 欄位 | 用途 |
|---|---|
| `token_hash` PK | 重設連結裡 Token 的雜湊 |
| `user_id` | 要重設哪個帳號的密碼 |
| `expires_at` | 連結有效期限（Unix epoch 秒數，管理者可指定分鐘數） |
| `created_at`、`used_at` | 建立時間、是否已使用過（Unix epoch 秒數，用過即失效） |
| `issued_by` | 核准並核發連結的管理者，用於寄件者與後續密碼變更通知追溯 |

#### `iam.mail_log` — 系統郵件寄送紀錄

記錄密碼重設、密碼已變更與信箱變更通知的收件帳號、遮罩後信箱、寄件管理者、
寄送結果及失敗原因。此表不保存信件內文、完整重設連結或 SMTP 密碼。

#### `iam.calendar_events` 與相關表 — 行程／待辦

`calendar_events` 保存事件時間、可見範圍、主要負責人、三種處理狀態、
到期日與提前提醒天數。建立者固定為唯一主要負責人；
`calendar_event_participants` 另外保存協助者與關注者，兩者皆可查看被加入的
私人事件並收到提醒。`calendar_event_links` 保存經驗證的 http/https 連結；
`calendar_events.related_content` 保存混合輸入的說明、備註與網址原文；
`calendar_event_attachments` 只保存附件中繼資料，檔案本體位於
`IAM_CALENDAR_ATTACHMENT_DIR`。

#### `iam.notifications` — 中央通知中心

通知以 `(source_client_id, external_ref)` 保證冪等。行事曆到期與提前提醒
同樣寫入這張表，因此可沿用既有的未讀數、標示已讀與目標連結功能；通知
只發給主要負責人、協助者與關注者，不會因事件設為部門或公司可見就廣播。
`dismissed_at` 用於通知中心軟清除，保留來源系統查詢既有回覆所需的資料列。

---

### `pii` schema（對應 pii-system）

只列現在真的有在跑的表。舊的本機密碼登入表（`users`/`sessions`，SSO 上線前的產物）確認整組都是死代碼，沒有任何程式路徑會呼叫到，已隨 pii-system 遷移到 PostgreSQL 一併從 `backend/database.py` 移除。

#### `pii.app_users` — 從中央 IAM 同步過來的身分快取

| 欄位 | 用途 |
|---|---|
| `id` PK | 這個系統內部的識別碼 |
| `subject` UNIQUE | 對應中央 IAM 那邊的使用者 `sub`，是這張表跟中央身分連結的關鍵 |
| `username`、`display_name`、`role` | 從中央 IAM 拿到的身分資訊，每次登入時同步更新 |
| `is_active` | 本系統內是否可用 |
| `created_at`、`updated_at` | 建立/最後同步時間 |

#### `pii.app_sessions` — 這個系統自己的登入狀態

| 欄位 | 用途 |
|---|---|
| `id` PK、`user_id` | Session 屬於哪個帳號 |
| `expires_at` | 過期時間 |
| `revoked_at` | 是否已被登出/撤銷（不是用刪除的方式，保留紀錄） |
| `created_at` | 建立時間（目前只寫入備查，程式邏輯不會再讀取） |

#### `pii.audit_logs` — PII 處理操作的稽核紀錄

| 欄位 | 用途 |
|---|---|
| `id`、`timestamp` | 流水號、事件時間 |
| `username`、`role` | 誰、什麼角色做的操作 |
| `action` | 操作類型（去識別化、匯出等） |
| `filename`、`row_count` | 處理的檔案名稱與資料筆數 |
| `model_used` | 這次用哪個 Ollama 模型處理的 |
| `status`、`details` | 成功/失敗狀態、額外說明 |

---

## 尚未涵蓋的部分

- **meeting-system** 目前完全是檔案儲存（`outputs/`、`knowledge_base/` 底下的 JSON/文字檔），不是關聯式資料庫架構，本次 migration 不包含它。要不要之後另外設計 `meeting` schema，屬於獨立的後續決策。
- **跨主機連線方式**（SSH Tunnel、TLS、pg_hba.conf 限制）仍屬於實際部署環境的操作設定。
