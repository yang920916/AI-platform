-- Migration 0029：全員工電子郵件。
--
-- 背景：中央 IAM 帳號原本只有工號、姓名、部門與身份，沒有員工信箱，
-- 因此無法主動聯絡員工，忘記密碼時只能由管理者人工轉交重設連結。
-- 本 migration 新增信箱欄位，並補上密碼重設信與寄送紀錄需要的結構。
--
-- 設計重點：
-- 1. 新增欄位一律允許 NULL，既有帳號與既有功能不受影響；沒有信箱的帳號
--    維持原本由管理者交付連結的流程。
-- 2. 信箱統一以小寫儲存，由資料庫約束保證，比對時不用再處理大小寫。
-- 3. 唯一性只針對「未刪除」的帳號：帳號軟刪除後信箱可以給別人使用。
-- 4. 信箱只能透過帳號建立與批次匯入寫入，使用者無法
--    自行修改，避免取得登入狀態的人改信箱後再重設密碼。

ALTER TABLE iam.users
    ADD COLUMN email TEXT,
    ADD COLUMN email_updated_at BIGINT,
    ADD COLUMN email_updated_source TEXT,
    ADD CONSTRAINT users_email_lowercase CHECK (email IS NULL OR email = lower(email)),
    ADD CONSTRAINT users_email_format CHECK (email IS NULL OR email ~ '^[^@[:space:]]+@[^@[:space:]]+$'),
    ADD CONSTRAINT users_email_source_valid CHECK (
        email_updated_source IS NULL OR email_updated_source IN ('bulk_import', 'admin_edit', 'account_create')
    );

CREATE UNIQUE INDEX users_email_unique_idx ON iam.users (email)
    WHERE email IS NOT NULL AND deleted_at IS NULL;

COMMENT ON COLUMN iam.users.email IS '員工公司電子郵件（HCL Notes 信箱），統一小寫；NULL 代表尚未登記。僅管理者可寫入，使用者無法自行修改。同一個信箱在未刪除的帳號中只能出現一次。';
COMMENT ON COLUMN iam.users.email_updated_at IS '信箱最後一次異動時間（Unix epoch 秒數）';
COMMENT ON COLUMN iam.users.email_updated_source IS '信箱最後一次異動的來源：bulk_import（批次匯入）、admin_edit（工程師緊急資料修復）、account_create（建立帳號時帶入）';

-- 記錄是哪位管理者核准並核發這張重設連結：寄件者顯示為核准的管理者，
-- 使用者重設完成後的「密碼已變更」通知也沿用同一位管理者的名義寄出。
-- 管理者帳號被刪除時保留連結紀錄，欄位改為 NULL。
ALTER TABLE iam.password_reset_tokens
    ADD COLUMN issued_by UUID REFERENCES iam.users(id) ON DELETE SET NULL;

COMMENT ON COLUMN iam.password_reset_tokens.issued_by IS '核准並核發這張重設連結的管理者；經由命令列核發時為 NULL';

-- 郵件寄送紀錄：只記「誰寄給誰、結果如何」，不保存信件內文與重設連結。
CREATE TABLE iam.mail_log (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at        BIGINT NOT NULL,
    kind              TEXT NOT NULL CHECK (kind IN ('password_reset', 'password_changed', 'email_changed')),
    recipient_user_id UUID REFERENCES iam.users(id) ON DELETE SET NULL,
    recipient_masked  TEXT,
    sender_user_id    UUID REFERENCES iam.users(id) ON DELETE SET NULL,
    status            TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'skipped')),
    detail            TEXT
);

CREATE INDEX mail_log_recipient_idx ON iam.mail_log (recipient_user_id, created_at DESC);
CREATE INDEX mail_log_created_idx ON iam.mail_log (created_at DESC);

COMMENT ON TABLE  iam.mail_log IS '中央 IAM 寄出的系統信件紀錄（密碼重設、密碼已變更、信箱變更通知）；不保存信件內文與重設連結';
COMMENT ON COLUMN iam.mail_log.kind IS '信件類型：password_reset、password_changed、email_changed';
COMMENT ON COLUMN iam.mail_log.recipient_masked IS '收件信箱（已遮罩，例如 a***@corp.example），避免紀錄表本身變成信箱名單';
COMMENT ON COLUMN iam.mail_log.sender_user_id IS '以其名義寄出的管理者；固定寄件帳號模式為 NULL';
COMMENT ON COLUMN iam.mail_log.status IS 'sent 已交給郵件伺服器、failed 寄送失敗、skipped 因條件不符而未寄出（寄信功能關閉、沒有信箱等）';
COMMENT ON COLUMN iam.mail_log.detail IS '失敗或略過的原因，不含信件內容與連結';
