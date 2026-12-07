-- Migration 0018：中央通知中心。
--
-- 下游系統用自己既有的 OAuth client_id／client_secret 呼叫 central-iam
-- 建立通知，通知來源因此是經過驗證的 client，不接受瀏覽器自行宣告來源。
-- external_ref 是下游事件的固定識別碼（例如 meeting run_id）；同一來源重試
-- 同一事件時只會更新既有通知，不會讓使用者收到重複項目。

CREATE TABLE iam.notifications (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID NOT NULL REFERENCES iam.users(id) ON DELETE CASCADE,
    source_client_id TEXT NOT NULL REFERENCES iam.clients(client_id) ON DELETE CASCADE,
    external_ref     TEXT NOT NULL,
    category         TEXT NOT NULL DEFAULT 'general',
    title            TEXT NOT NULL,
    message          TEXT NOT NULL,
    target_path      TEXT,
    action_type      TEXT NOT NULL DEFAULT 'none'
                     CHECK (action_type IN ('none', 'approve_reject')),
    response_value   TEXT CHECK (response_value IS NULL OR response_value IN ('approved', 'rejected')),
    created_at       BIGINT NOT NULL,
    read_at          BIGINT,
    responded_at     BIGINT,
    CONSTRAINT notifications_source_event_unique UNIQUE (source_client_id, external_ref),
    CONSTRAINT notifications_response_consistent CHECK (
        (response_value IS NULL AND responded_at IS NULL)
        OR (action_type = 'approve_reject' AND response_value IS NOT NULL AND responded_at IS NOT NULL)
    )
);

COMMENT ON TABLE iam.notifications IS '跨系統中央通知中心；通知持續保留，直到使用者讀取或處理';
COMMENT ON COLUMN iam.notifications.source_client_id IS '以 client_secret 驗證過的通知來源，不採信呼叫端自報名稱';
COMMENT ON COLUMN iam.notifications.external_ref IS '來源系統的事件識別碼，用於重試冪等與查詢處理結果';
COMMENT ON COLUMN iam.notifications.target_path IS '來源系統內的相對路徑；中央平台依已知 client 對應公開 port，不接受任意外部網址';
COMMENT ON COLUMN iam.notifications.action_type IS 'none 為一般通知；approve_reject 會顯示同意／不同意按鈕';
COMMENT ON COLUMN iam.notifications.response_value IS '使用者的處理結果；來源系統可透過受保護 API 查詢';

CREATE INDEX idx_iam_notifications_user_created
    ON iam.notifications (user_id, created_at DESC);

CREATE INDEX idx_iam_notifications_user_unread
    ON iam.notifications (user_id, created_at DESC)
    WHERE read_at IS NULL;
