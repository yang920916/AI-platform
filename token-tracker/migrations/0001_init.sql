-- 額度監控（token-tracker）核心資料表。
--
-- 獨立的 migration 管線（比照 mk-dashboard-system／rag-system）：由 token-tracker/scripts/migrate.sh
-- 套用，追蹤表是 __SCHEMA__.schema_migrations，不碰共用的 public.schema_migrations。
-- __SCHEMA__ 與 __SVC_ROLE__ 由 migrate.sh 在套用前替換（正式環境是 token_tracker／
-- token_tracker_svc；整合測試會換成臨時的名稱）。
--
-- 設計重點：
--   * 員工身分以中央 IAM 為主人，這裡只存帳號代號（owner_username）與當時的顯示名稱。
--   * 本系統只保存「5 小時」與「每週」兩個額度的最近一次回報；不存對話、不存 token 數、
--     不存任何供應商的登入憑證。回報由使用者電腦上的小程式送來，只憑「連結碼」識別是哪個帳號，
--     連結碼只存雜湊值（link_token_hash，資料庫總覽會整欄遮罩）。
--   * 欄位名稱刻意避開「資料庫總覽」的敏感字詞（password、token、secret、hash、credential…），
--     只有真的敏感的連結碼雜湊使用它，讓它被整欄遮罩。

COMMENT ON SCHEMA __SCHEMA__ IS '額度監控：每位成員連結的 Codex／Claude 帳號，以及「5 小時」「每週」額度的最近一次回報。';

-- 一位成員連結的一個供應商帳號。刪除這一列＝斷開連結，額度快照與提醒狀態一併消失。
CREATE TABLE __SCHEMA__.accounts (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_username        text NOT NULL CHECK (length(btrim(owner_username)) BETWEEN 1 AND 100),
    owner_name            text NOT NULL DEFAULT '',
    provider              text NOT NULL CHECK (provider IN ('codex', 'claude')),
    display_name          text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 40),
    link_token_hash       text NOT NULL UNIQUE,
    identity_id           text,
    account_hint          text,
    plan                  text,
    created_at            timestamptz NOT NULL DEFAULT now(),
    refresh_requested_at  timestamptz
);
COMMENT ON TABLE __SCHEMA__.accounts IS '成員連結的供應商帳號（Codex／Claude）。一列一個帳號；刪除即斷開連結。';
COMMENT ON COLUMN __SCHEMA__.accounts.owner_username IS '連結這個帳號的成員（中央 IAM 帳號代號）。';
COMMENT ON COLUMN __SCHEMA__.accounts.owner_name IS '成員的顯示名稱（取自登入時的中央 IAM 資料，僅供總覽顯示）。';
COMMENT ON COLUMN __SCHEMA__.accounts.display_name IS '成員替這個帳號取的顯示名稱。';
COMMENT ON COLUMN __SCHEMA__.accounts.link_token_hash IS '連結碼的 SHA-256 雜湊；連結碼本身只在建立當下顯示一次，不保存。';
COMMENT ON COLUMN __SCHEMA__.accounts.identity_id IS '供應商帳號身分的短雜湊，只用來比對「同一位成員是否重複連結同一個供應商帳號」，無法還原。';
COMMENT ON COLUMN __SCHEMA__.accounts.account_hint IS '回報程式送來的遮罩後識別（例如 ch***@gmail.com），幫成員分辨帳號。';
COMMENT ON COLUMN __SCHEMA__.accounts.plan IS '供應商回報的方案名稱（例如 Pro、Team）。';
COMMENT ON COLUMN __SCHEMA__.accounts.refresh_requested_at IS '成員按「立即更新」的時間；回報程式下次詢問時看到就馬上回報。';

CREATE INDEX accounts_owner_idx ON __SCHEMA__.accounts (owner_username);
-- 同一位成員不能重複連結同一個供應商帳號。
CREATE UNIQUE INDEX accounts_owner_identity_uidx
    ON __SCHEMA__.accounts (owner_username, provider, identity_id) WHERE identity_id IS NOT NULL;

-- 每個帳號最近一次的額度回報（只留最新一份）。
CREATE TABLE __SCHEMA__.snapshots (
    account_id              uuid PRIMARY KEY REFERENCES __SCHEMA__.accounts (id) ON DELETE CASCADE,
    reported_at             timestamptz NOT NULL,
    last_ok_at              timestamptz,
    report_status           text NOT NULL CHECK (report_status IN ('ok', 'auth_failed', 'error')),
    report_message          text,
    five_hour_used_percent  numeric(5, 2) CHECK (five_hour_used_percent BETWEEN 0 AND 100),
    five_hour_resets_at     timestamptz,
    weekly_used_percent     numeric(5, 2) CHECK (weekly_used_percent BETWEEN 0 AND 100),
    weekly_resets_at        timestamptz,
    problem_alerted         boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE __SCHEMA__.snapshots IS '每個帳號最近一次的額度回報；只保留最新一份，不存歷史。';
COMMENT ON COLUMN __SCHEMA__.snapshots.reported_at IS '最近一次收到回報（不論成功與否）的時間。';
COMMENT ON COLUMN __SCHEMA__.snapshots.last_ok_at IS '最近一次成功讀到額度的時間；從未成功為空。';
COMMENT ON COLUMN __SCHEMA__.snapshots.report_status IS 'ok＝成功；auth_failed＝授權失效；error＝其他錯誤。';
COMMENT ON COLUMN __SCHEMA__.snapshots.problem_alerted IS '這一段「授權失效或久未回報」是否已通知過使用者；恢復正常後歸零。';

-- 額度提醒（80%、95%）的去重狀態：同一個額度在同一個重設週期內，每個門檻只通知一次。
CREATE TABLE __SCHEMA__.alert_state (
    account_id   uuid NOT NULL REFERENCES __SCHEMA__.accounts (id) ON DELETE CASCADE,
    window_id    text NOT NULL CHECK (window_id IN ('five_hour', 'weekly')),
    level        integer NOT NULL CHECK (level >= 0),
    period_ends  timestamptz,
    PRIMARY KEY (account_id, window_id)
);
COMMENT ON TABLE __SCHEMA__.alert_state IS '每個額度視窗已通知到哪個門檻（level）與該重設週期的結束時間，重設後歸零。';

-- 個人設定：是否接收額度提醒（沒有這一列＝預設開啟）。
CREATE TABLE __SCHEMA__.preferences (
    username        text PRIMARY KEY,
    alerts_enabled  boolean NOT NULL DEFAULT true,
    updated_at      timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE __SCHEMA__.preferences IS '成員的個人設定（目前只有「是否接收額度提醒」）。';

-- 稽核紀錄：只能新增與讀取，應用程式帳號沒有修改與刪除的權限。
CREATE TABLE __SCHEMA__.audit_log (
    id              bigserial PRIMARY KEY,
    at              timestamptz NOT NULL DEFAULT now(),
    actor           text NOT NULL,
    action          text NOT NULL CHECK (action IN ('linked', 'rotated', 'unlinked', 'admin_disabled', 'auth_failed', 'access_revoked')),
    owner_username  text NOT NULL,
    account_id      uuid,
    account_label   text NOT NULL DEFAULT '',
    detail          text NOT NULL DEFAULT ''
);
COMMENT ON TABLE __SCHEMA__.audit_log IS '稽核紀錄：連結、換連結碼、斷開、管理者停用、授權失效、失去權限後自動清除。只新增、不修改，超過一年由 purge_old_audit() 清除。';
COMMENT ON COLUMN __SCHEMA__.audit_log.account_id IS '被操作的帳號；帳號刪除後這裡仍保留（不設外鍵），讓紀錄完整。';
CREATE INDEX audit_log_at_idx ON __SCHEMA__.audit_log (at DESC);

-- bootstrap_roles.sql 設的預設權限會把四種寫入都給應用程式帳號；稽核紀錄要收回修改與刪除。
REVOKE UPDATE, DELETE, TRUNCATE ON __SCHEMA__.audit_log FROM __SVC_ROLE__;

-- 保留一年：不能讓應用程式帳號自己刪（那樣就能刪任何紀錄），所以用固定「超過一年」的函式，
-- 以建立者（migration 帳號）的權限執行；沒有參數，呼叫端無法改成「全部刪掉」。
CREATE FUNCTION __SCHEMA__.purge_old_audit() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = __SCHEMA__, pg_temp AS $$
DECLARE
    removed integer;
BEGIN
    DELETE FROM audit_log WHERE at < now() - interval '1 year';
    GET DIAGNOSTICS removed = ROW_COUNT;
    RETURN removed;
END
$$;
REVOKE ALL ON FUNCTION __SCHEMA__.purge_old_audit() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION __SCHEMA__.purge_old_audit() TO __SVC_ROLE__;
