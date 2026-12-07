-- 工具間助理 V3：建議部門的送出快照，以及確認 TODO 卡片已刪除的時間。
ALTER TABLE __SCHEMA__.submissions
    ADD COLUMN suggested_department text NOT NULL DEFAULT '' CHECK (char_length(suggested_department) <= 2000),
    ADD COLUMN todo_card_deleted_at timestamptz;
