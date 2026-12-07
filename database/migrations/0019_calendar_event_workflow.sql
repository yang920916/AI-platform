-- Migration 0019：行事曆第一階段待辦能力。
--
-- 事件建立者維持唯一主要負責人；協助者／關注者使用獨立關聯表，不把
-- 多個人塞進單一文字欄位。狀態固定為進行中、已完成、取消。due_on 是
-- 使用者所在時區的一個日曆日期，reminder_days_before 則表示提前幾天在
-- 中央通知中心提醒；到期當天的通知不受此欄位影響，一律會顯示。

ALTER TABLE iam.calendar_events
    ADD COLUMN status TEXT NOT NULL DEFAULT 'in_progress',
    ADD COLUMN due_on DATE,
    ADD COLUMN reminder_days_before INTEGER,
    ADD COLUMN completed_at BIGINT;

ALTER TABLE iam.calendar_events
    ADD CONSTRAINT calendar_events_status_valid
        CHECK (status IN ('in_progress', 'completed', 'cancelled')),
    ADD CONSTRAINT calendar_events_reminder_days_valid
        CHECK (reminder_days_before IS NULL OR reminder_days_before BETWEEN 0 AND 365),
    ADD CONSTRAINT calendar_events_completed_at_consistent
        CHECK ((status = 'completed' AND completed_at IS NOT NULL)
            OR (status <> 'completed' AND completed_at IS NULL));

CREATE TABLE iam.calendar_event_participants (
    event_id   UUID NOT NULL REFERENCES iam.calendar_events(id) ON DELETE CASCADE,
    user_id    UUID NOT NULL REFERENCES iam.users(id) ON DELETE CASCADE,
    role       TEXT NOT NULL CHECK (role IN ('collaborator', 'watcher')),
    created_at BIGINT NOT NULL,
    PRIMARY KEY (event_id, user_id)
);

CREATE INDEX idx_calendar_event_participants_user
    ON iam.calendar_event_participants(user_id, event_id);

CREATE TABLE iam.calendar_event_links (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id   UUID NOT NULL REFERENCES iam.calendar_events(id) ON DELETE CASCADE,
    url        TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    UNIQUE (event_id, url)
);

CREATE INDEX idx_calendar_event_links_event
    ON iam.calendar_event_links(event_id);

CREATE TABLE iam.calendar_event_attachments (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id         UUID NOT NULL REFERENCES iam.calendar_events(id) ON DELETE CASCADE,
    uploader_user_id UUID NOT NULL REFERENCES iam.users(id) ON DELETE RESTRICT,
    stored_name      TEXT NOT NULL,
    original_name    TEXT NOT NULL,
    content_type     TEXT,
    size_bytes       BIGINT NOT NULL CHECK (size_bytes > 0),
    created_at       BIGINT NOT NULL
);

CREATE INDEX idx_calendar_event_attachments_event
    ON iam.calendar_event_attachments(event_id);

CREATE INDEX idx_calendar_events_due_active
    ON iam.calendar_events(due_on)
    WHERE status = 'in_progress' AND due_on IS NOT NULL;

COMMENT ON COLUMN iam.calendar_events.status IS '事件處理狀態：in_progress／completed／cancelled。';
COMMENT ON COLUMN iam.calendar_events.due_on IS '到期日，只表示當地日曆日期，不包含時間。';
COMMENT ON COLUMN iam.calendar_events.reminder_days_before IS '提前幾天提醒；NULL 表示不發提前提醒，到期日通知仍會顯示。';
COMMENT ON TABLE iam.calendar_event_participants IS '事件協助者與關注者；建立者仍是 calendar_events.owner_user_id。';
COMMENT ON TABLE iam.calendar_event_links IS '事件附加的 http/https 連結。';
COMMENT ON TABLE iam.calendar_event_attachments IS '事件附件中繼資料；檔案本體存放於 IAM_CALENDAR_ATTACHMENT_DIR。';
