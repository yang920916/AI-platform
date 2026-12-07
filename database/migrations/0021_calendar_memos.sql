-- Migration 0021：把私人備忘錄與多人事件拆成明確的資料類型。
--
-- 舊資料一律視為 event，保持既有行為。memo 由後端固定為僅建立者可見、
-- 全天、單日且不可重複；資料庫也保存最重要的不變條件，避免繞過表單後
-- 寫入可分享的「私人備忘錄」。附件與連結仍沿用既有關聯表。

ALTER TABLE iam.calendar_events
    ADD COLUMN entry_type TEXT NOT NULL DEFAULT 'event';

ALTER TABLE iam.calendar_events
    ADD CONSTRAINT calendar_events_entry_type_valid
        CHECK (entry_type IN ('event', 'memo')),
    ADD CONSTRAINT calendar_memos_are_personal
        CHECK (
            entry_type <> 'memo'
            OR (
                visibility = 'private'
                AND department IS NULL
                AND recurrence_group_id IS NULL
                AND is_all_day = TRUE
                AND due_on IS NOT NULL
            )
        );

CREATE INDEX idx_calendar_events_owner_memos_date
    ON iam.calendar_events(owner_user_id, starts_at)
    WHERE entry_type = 'memo';

COMMENT ON COLUMN iam.calendar_events.entry_type IS '行事曆項目類型：event=可協作追蹤事件；memo=僅建立者本人可見的單日備忘錄。';
