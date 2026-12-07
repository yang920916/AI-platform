-- Migration 0020：改善行事曆相關資訊輸入與通知中心清除體驗。
--
-- related_content 保存使用者輸入的說明、備註與網址原文；網址仍另外抽取到
-- calendar_event_links，維持既有的安全驗證與可點擊連結。dismissed_at 採
-- 軟清除，避免刪除需要回覆的通知紀錄，也避免行事曆輪詢立刻重建剛清除的
-- 到期提醒。

ALTER TABLE iam.calendar_events
    ADD COLUMN related_content TEXT NOT NULL DEFAULT '';

ALTER TABLE iam.notifications
    ADD COLUMN dismissed_at BIGINT;

CREATE INDEX idx_notifications_user_visible_created
    ON iam.notifications(user_id, created_at DESC)
    WHERE dismissed_at IS NULL;

COMMENT ON COLUMN iam.calendar_events.related_content IS '事件相關說明、備註與網址原文；網址另存於 calendar_event_links。';
COMMENT ON COLUMN iam.notifications.dismissed_at IS '使用者從通知中心清除的時間；NULL 表示仍顯示。';
