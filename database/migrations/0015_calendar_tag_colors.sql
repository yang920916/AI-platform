-- Migration 0015: 「標記」從三個固定語意值（工作／私人行程／重複行程）
-- 改成純視覺用的五種顏色（red/orange/yellow/green/blue），代表什麼意思
-- 完全由使用者自己決定——伺服器只存顏色代碼，實際的自訂圖例文字存在
-- 瀏覽器 localStorage（見 /calendar 頁面的圖例卡片），不是共用的伺服器
-- 端設定，也不需要為此另外開一張表。
--
-- 「重複行程」不再是標記的其中一個值，改成新增事件時獨立的一個開關
-- （is_recurring，只在建立當下有意義，見 app.py 的 event_time_error／
-- parse_event_form）；一筆事件是不是屬於某個重複系列，本來就已經用
-- recurrence_group_id 是否有值來判斷，不需要另外存欄位。

ALTER TABLE iam.calendar_events DROP CONSTRAINT calendar_events_tag_valid;

UPDATE iam.calendar_events SET tag = 'orange' WHERE tag = 'work';
UPDATE iam.calendar_events SET tag = 'green' WHERE tag = 'personal';
UPDATE iam.calendar_events SET tag = 'blue' WHERE tag = 'recurring';

ALTER TABLE iam.calendar_events ALTER COLUMN tag SET DEFAULT 'orange';
ALTER TABLE iam.calendar_events
    ADD CONSTRAINT calendar_events_tag_valid CHECK (tag IN ('red', 'orange', 'yellow', 'green', 'blue'));

COMMENT ON COLUMN iam.calendar_events.tag IS '純視覺標記顏色（red/orange/yellow/green/blue），預設橘色；代表什麼意思由使用者自己在 /calendar 頁面的圖例卡片自訂，存在瀏覽器 localStorage，不是伺服器端設定。';
