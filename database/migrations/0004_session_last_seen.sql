-- Migration 0004: track each session's last activity time, so idle
-- sessions can be expired separately from the fixed absolute TTL, and
-- admins can see which accounts currently have a live session.

ALTER TABLE iam.sessions ADD COLUMN last_seen_at BIGINT;
UPDATE iam.sessions SET last_seen_at = created_at WHERE last_seen_at IS NULL;
ALTER TABLE iam.sessions ALTER COLUMN last_seen_at SET NOT NULL;

COMMENT ON COLUMN iam.sessions.last_seen_at IS '這個 Session 最後一次被使用（通過驗證）的時間（Unix epoch 秒數），用來判斷閒置逾時，跟 expires_at 那個固定到期時間分開判斷。';

CREATE INDEX idx_iam_sessions_last_seen ON iam.sessions(last_seen_at);
