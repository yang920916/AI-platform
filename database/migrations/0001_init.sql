-- Migration 0001: initial PostgreSQL schema for the central IAM and PII
-- services, migrated from their current SQLite databases
-- (central-iam/data/iam.sqlite3, pii-system/data/app.sqlite3).
--
-- Scope: only tables/columns that are actually read or written by the live
-- application code today. `iam.users.avatar_color` was dropped during this
-- migration (dead column, no per-user avatar color feature exists).
-- PII's legacy `users`/`sessions` tables (pre-SSO local login) are
-- intentionally NOT included here; they are unreferenced by any live code
-- path and are tracked separately for removal from the SQLite source.
--
-- The `iam` schema deliberately uses BIGINT (Unix epoch seconds) instead of
-- TIMESTAMPTZ, and INTEGER instead of BOOLEAN, and TEXT instead of JSONB for
-- `clients.redirect_uris` — matching exactly what central-iam/app.py's
-- existing Python code already produces/consumes (utc_now() returns int,
-- active/success are 0/1, redirect_uris is json.dumps'd text). This keeps
-- the SQLite -> Postgres code migration a syntax-level port instead of a
-- semantic rewrite of the auth/session logic. See database/README.md.
--
-- Apply through database/scripts/migrate.sh so the schema change and its
-- schema_migrations record are committed atomically.

CREATE SCHEMA IF NOT EXISTS iam;
CREATE SCHEMA IF NOT EXISTS pii;

-- =========================================================================
-- iam schema — central-iam
-- =========================================================================

CREATE TABLE iam.users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username        TEXT UNIQUE NOT NULL,
    display_name    TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    active          INTEGER NOT NULL DEFAULT 1,
    avatar_filename TEXT,
    created_at      BIGINT NOT NULL
);

COMMENT ON TABLE  iam.users IS '中央帳號主表：所有新系統共用的登入身分來源';
COMMENT ON COLUMN iam.users.id IS '帳號的不可變識別碼，其他表一律關聯此欄位，不使用 username';
COMMENT ON COLUMN iam.users.username IS '登入用帳號／員編，比對時一律轉小寫';
COMMENT ON COLUMN iam.users.display_name IS '畫面顯示姓名，使用者可於個人設定自行修改';
COMMENT ON COLUMN iam.users.password_hash IS 'scrypt 加鹽雜湊後的密碼，絕不存明文';
COMMENT ON COLUMN iam.users.active IS '帳號啟用/停用開關（0/1），停用後登入、Session、OAuth 一律拒絕';
COMMENT ON COLUMN iam.users.avatar_filename IS '大頭照實際檔名，NULL 代表未上傳，畫面改顯示姓名首字';
COMMENT ON COLUMN iam.users.created_at IS '帳號建立時間（Unix epoch 秒數，對應 app.py 的 utc_now()）';


CREATE TABLE iam.clients (
    client_id           TEXT PRIMARY KEY,
    client_secret_hash  TEXT NOT NULL,
    name                TEXT NOT NULL,
    redirect_uris       TEXT NOT NULL DEFAULT '[]',
    created_at          BIGINT NOT NULL
);

COMMENT ON TABLE  iam.clients IS '已接入中央 IAM 的各系統（meeting-system、pii-system…）及中央平台自身';
COMMENT ON COLUMN iam.clients.client_id IS '各系統的唯一代號，OAuth 流程與角色指派皆以此區分系統';
COMMENT ON COLUMN iam.clients.client_secret_hash IS '該系統與中央 IAM 交換 Token 時使用的密鑰（雜湊儲存）';
COMMENT ON COLUMN iam.clients.name IS '顯示用系統名稱';
COMMENT ON COLUMN iam.clients.redirect_uris IS 'OAuth 回跳網址白名單（JSON 陣列字串，app.py 端 json.dumps/json.loads），避免授權碼被導向未授權網址';
COMMENT ON COLUMN iam.clients.created_at IS 'Client 註冊時間（Unix epoch 秒數）';


CREATE TABLE iam.user_roles (
    user_id   UUID NOT NULL REFERENCES iam.users(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES iam.clients(client_id) ON DELETE CASCADE,
    role      TEXT NOT NULL,
    PRIMARY KEY (user_id, client_id, role)
);

COMMENT ON TABLE  iam.user_roles IS '權限核心表：標示「哪個帳號」在「哪個系統」擁有「什麼角色」';
COMMENT ON COLUMN iam.user_roles.user_id IS '對應 iam.users.id';
COMMENT ON COLUMN iam.user_roles.client_id IS '對應 iam.clients.client_id，決定角色歸屬哪個系統';
COMMENT ON COLUMN iam.user_roles.role IS '角色字串，例如 meeting:admin、pii:user、iam:super_admin';


CREATE TABLE iam.sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    UUID NOT NULL REFERENCES iam.users(id) ON DELETE CASCADE,
    expires_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL
);

COMMENT ON TABLE  iam.sessions IS '中央平台（/portal）本身的登入狀態';
COMMENT ON COLUMN iam.sessions.token_hash IS 'Cookie 內 Session Token 的雜湊值，不存明文 Token';
COMMENT ON COLUMN iam.sessions.user_id IS '此 Session 屬於哪個帳號';
COMMENT ON COLUMN iam.sessions.expires_at IS '過期時間（Unix epoch 秒數），超過即視為未登入';
COMMENT ON COLUMN iam.sessions.created_at IS 'Session 建立時間（Unix epoch 秒數），供裝置登入紀錄查詢';

CREATE INDEX idx_iam_sessions_user ON iam.sessions(user_id);


CREATE TABLE iam.authorization_codes (
    code_hash       TEXT PRIMARY KEY,
    user_id         UUID NOT NULL REFERENCES iam.users(id) ON DELETE CASCADE,
    client_id       TEXT NOT NULL REFERENCES iam.clients(client_id) ON DELETE CASCADE,
    redirect_uri    TEXT NOT NULL,
    scope           TEXT NOT NULL,
    nonce           TEXT,
    code_challenge  TEXT NOT NULL,
    expires_at      BIGINT NOT NULL,
    used_at         BIGINT
);

COMMENT ON TABLE  iam.authorization_codes IS 'OAuth2 授權碼，一次性且 120 秒到期';
COMMENT ON COLUMN iam.authorization_codes.code_hash IS '授權碼雜湊，used_at 非 NULL 即失效，防止重放';
COMMENT ON COLUMN iam.authorization_codes.user_id IS '這次登入的使用者';
COMMENT ON COLUMN iam.authorization_codes.client_id IS '要登入的目標系統';
COMMENT ON COLUMN iam.authorization_codes.redirect_uri IS '換 Token 時須與原始請求一致，防止授權碼被轉送到別的網址';
COMMENT ON COLUMN iam.authorization_codes.scope IS '本次授權要求的資料範圍';
COMMENT ON COLUMN iam.authorization_codes.nonce IS '防止重放攻擊的隨機值';
COMMENT ON COLUMN iam.authorization_codes.code_challenge IS 'PKCE 驗證用，防止授權碼於傳輸中途被攔截冒用';
COMMENT ON COLUMN iam.authorization_codes.expires_at IS '授權碼到期時間（Unix epoch 秒數，120 秒後過期）';
COMMENT ON COLUMN iam.authorization_codes.used_at IS '是否已被兌換過（Unix epoch 秒數），非 NULL 即不可再使用';

CREATE INDEX idx_iam_authz_codes_user ON iam.authorization_codes(user_id);


CREATE TABLE iam.audit_logs (
    id         BIGSERIAL PRIMARY KEY,
    created_at BIGINT NOT NULL,
    event      TEXT NOT NULL,
    username   TEXT,
    client_id  TEXT,
    success    INTEGER NOT NULL,
    source_ip  TEXT,
    detail     TEXT
);

COMMENT ON TABLE  iam.audit_logs IS '登入與管理操作稽核紀錄';
COMMENT ON COLUMN iam.audit_logs.created_at IS '事件發生時間（Unix epoch 秒數）';
COMMENT ON COLUMN iam.audit_logs.event IS '事件類型，例如 login、admin_toggle_active、admin_grant_role';
COMMENT ON COLUMN iam.audit_logs.username IS '操作者或被操作的帳號';
COMMENT ON COLUMN iam.audit_logs.client_id IS '事件關聯的系統，可為 NULL（例如中央平台自身事件）';
COMMENT ON COLUMN iam.audit_logs.success IS '事件是否成功（0/1）';
COMMENT ON COLUMN iam.audit_logs.source_ip IS '來源 IP，供異常登入追查';
COMMENT ON COLUMN iam.audit_logs.detail IS '額外說明文字';

CREATE INDEX idx_iam_audit_created ON iam.audit_logs(created_at DESC);


CREATE TABLE iam.password_reset_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id    UUID NOT NULL REFERENCES iam.users(id) ON DELETE CASCADE,
    expires_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL,
    used_at    BIGINT
);

COMMENT ON TABLE  iam.password_reset_tokens IS '忘記密碼的一次性重設連結';
COMMENT ON COLUMN iam.password_reset_tokens.token_hash IS '重設連結內 Token 的雜湊值';
COMMENT ON COLUMN iam.password_reset_tokens.user_id IS '要重設密碼的帳號';
COMMENT ON COLUMN iam.password_reset_tokens.expires_at IS '連結有效期限（Unix epoch 秒數，管理者可指定分鐘數）';
COMMENT ON COLUMN iam.password_reset_tokens.created_at IS '連結建立時間（Unix epoch 秒數）';
COMMENT ON COLUMN iam.password_reset_tokens.used_at IS '是否已使用過（Unix epoch 秒數），非 NULL 即不可再使用';


-- =========================================================================
-- pii schema — pii-system
--
-- Only the actively-used SSO-backed tables are included. The legacy
-- users/sessions tables (pre-SSO local login) were dead code (unreferenced
-- by any live path) and have been removed from pii-system/backend/
-- database.py as part of this migration.
--
-- Like the iam schema, types here match what pii-system's existing
-- Python code already produces: is_active is INTEGER (0/1, not BOOLEAN),
-- created_at/updated_at/revoked_at are TEXT (utc_now() already returns an
-- ISO-8601 string, not a datetime object), and app_sessions.expires_at is
-- BIGINT (Unix epoch seconds — it's also embedded verbatim as the JWT `exp`
-- claim, which must stay a plain int per the JWT spec, not TIMESTAMPTZ).
-- =========================================================================

CREATE TABLE pii.app_users (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subject      TEXT UNIQUE NOT NULL,
    username     TEXT NOT NULL,
    display_name TEXT NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('user', 'admin')),
    is_active    INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

COMMENT ON TABLE  pii.app_users IS '從中央 IAM 同步過來的身分快取（本系統自己的授權判斷用）';
COMMENT ON COLUMN pii.app_users.subject IS '對應中央 IAM 的使用者 sub，是與中央身分連結的關鍵欄位';
COMMENT ON COLUMN pii.app_users.username IS '帳號名稱，每次登入自中央 IAM 同步更新';
COMMENT ON COLUMN pii.app_users.display_name IS '顯示姓名，每次登入自中央 IAM 同步更新';
COMMENT ON COLUMN pii.app_users.role IS '本系統內角色：user 或 admin，每次登入自中央 IAM 同步更新';
COMMENT ON COLUMN pii.app_users.is_active IS '本系統內是否可用（0/1）';
COMMENT ON COLUMN pii.app_users.created_at IS '第一次登入本系統的時間（ISO-8601 字串，對應 utc_now()）';
COMMENT ON COLUMN pii.app_users.updated_at IS '最後一次身分同步時間（ISO-8601 字串）';


CREATE TABLE pii.app_sessions (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id    UUID NOT NULL REFERENCES pii.app_users(id) ON DELETE CASCADE,
    expires_at BIGINT NOT NULL,
    revoked_at TEXT,
    created_at TEXT NOT NULL
);

COMMENT ON TABLE  pii.app_sessions IS '本系統自己的登入狀態（與中央 IAM 的 Session 分開管理）';
COMMENT ON COLUMN pii.app_sessions.user_id IS '對應 pii.app_users.id';
COMMENT ON COLUMN pii.app_sessions.expires_at IS '過期時間（Unix epoch 秒數，同時也是 JWT exp claim）';
COMMENT ON COLUMN pii.app_sessions.revoked_at IS '是否已登出/撤銷（ISO-8601 字串），非 NULL 即失效（以標記取代刪除，保留紀錄）';
COMMENT ON COLUMN pii.app_sessions.created_at IS 'Session 建立時間（ISO-8601 字串，目前僅寫入備查，應用邏輯不會再讀取）';

CREATE INDEX idx_pii_sessions_user ON pii.app_sessions(user_id);


CREATE TABLE pii.audit_logs (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    "timestamp" TEXT NOT NULL,
    username   TEXT NOT NULL,
    role       TEXT NOT NULL,
    action     TEXT NOT NULL,
    filename   TEXT NOT NULL DEFAULT '-',
    row_count  INTEGER NOT NULL DEFAULT 0,
    model_used TEXT NOT NULL DEFAULT '-',
    status     TEXT NOT NULL DEFAULT 'SUCCESS',
    details    TEXT NOT NULL DEFAULT ''
);

COMMENT ON TABLE  pii.audit_logs IS 'PII 去識別化處理操作的稽核紀錄';
COMMENT ON COLUMN pii.audit_logs.username IS '操作者帳號';
COMMENT ON COLUMN pii.audit_logs.role IS '操作當下的角色（user/admin）';
COMMENT ON COLUMN pii.audit_logs.action IS '操作類型，例如去識別化、匯出';
COMMENT ON COLUMN pii.audit_logs.filename IS '處理的檔案名稱';
COMMENT ON COLUMN pii.audit_logs.row_count IS '處理的資料筆數';
COMMENT ON COLUMN pii.audit_logs.model_used IS '本次處理使用的 Ollama 模型';
COMMENT ON COLUMN pii.audit_logs.status IS '處理結果狀態，例如 SUCCESS/FAILED';
COMMENT ON COLUMN pii.audit_logs.details IS '額外說明文字';

CREATE INDEX idx_pii_audit_ts ON pii.audit_logs("timestamp" DESC);
