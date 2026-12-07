-- Migration 0013: /portal 歡迎卡片行事曆的事件功能——任何登入者都能建立
-- 事件，設定給誰看得到：只有自己（private）、指定一個部門（department，
-- 值比對 iam.users.department 的自由文字）、或公司全部人（company）。
-- 開始/結束時間存 BIGINT（Unix epoch 秒數），跟這個檔案裡其他時間欄位
-- 的慣例一致，不是另外引入 TIMESTAMPTZ。

CREATE TABLE iam.calendar_events (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id UUID NOT NULL REFERENCES iam.users(id) ON DELETE CASCADE,
    title         TEXT NOT NULL,
    starts_at     BIGINT NOT NULL,
    ends_at       BIGINT NOT NULL,
    visibility    TEXT NOT NULL CHECK (visibility IN ('private', 'department', 'company')),
    department    TEXT,
    created_at    BIGINT NOT NULL,
    updated_at    BIGINT NOT NULL,
    CONSTRAINT calendar_events_ends_after_starts CHECK (ends_at >= starts_at),
    CONSTRAINT calendar_events_department_matches_visibility
        CHECK ((visibility = 'department' AND department IS NOT NULL) OR (visibility <> 'department' AND department IS NULL))
);

COMMENT ON TABLE iam.calendar_events IS '/portal 歡迎卡片行事曆的使用者自建事件；visibility 決定誰看得到（private=只有建立者、department=同部門、company=全公司）。';
COMMENT ON COLUMN iam.calendar_events.owner_user_id IS '建立者，只有建立者本人或管理者能編輯/刪除。';
COMMENT ON COLUMN iam.calendar_events.department IS '僅在 visibility=department 時有值，比對 iam.users.department 的自由文字，不是外鍵（department 本身也不是獨立的維度表）。';

CREATE INDEX idx_calendar_events_range ON iam.calendar_events(starts_at, ends_at);
CREATE INDEX idx_calendar_events_owner ON iam.calendar_events(owner_user_id);
