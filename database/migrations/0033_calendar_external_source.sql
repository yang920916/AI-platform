-- Migration 0033: 下游系統（目前是管理部 TODO）自動寫進使用者行事曆的備忘錄。
--
-- 管理部 TODO 的卡片設了到期日，就會在成員的行事曆長出一則「備忘錄」，工具間首頁的「今日備忘」
-- 因此看得到。這些項目的正本在下游系統：日期、標題、完成狀態都由它同步過來，使用者在行事曆
-- 裡只能看、不能改或刪（否則下一輪同步會把改動蓋回去，或把刪掉的又長回來）。
-- source_client_id + source_ref 是下游系統給的穩定識別（同一張卡片、同一位成員永遠是同一筆）。

ALTER TABLE iam.calendar_events
    ADD COLUMN source_client_id TEXT,
    ADD COLUMN source_ref       TEXT,
    ADD COLUMN source_label     TEXT,
    ADD COLUMN source_path      TEXT;

ALTER TABLE iam.calendar_events
    ADD CONSTRAINT calendar_events_source_pair
        CHECK ((source_client_id IS NULL) = (source_ref IS NULL));

CREATE UNIQUE INDEX uq_calendar_events_source
    ON iam.calendar_events(source_client_id, source_ref)
    WHERE source_client_id IS NOT NULL;

COMMENT ON COLUMN iam.calendar_events.source_client_id IS '自動建立這筆項目的下游系統（iam.clients.client_id）；NULL 代表使用者自己建立。';
COMMENT ON COLUMN iam.calendar_events.source_ref IS '下游系統給的穩定識別，與 source_client_id 一起唯一；同步時用來判斷「新增、更新或移除」。';
COMMENT ON COLUMN iam.calendar_events.source_label IS '顯示用的來源系統名稱（例如「管理部 TODO」）。';
COMMENT ON COLUMN iam.calendar_events.source_path IS '回到來源系統那筆資料的相對路徑（例如卡片網址），中央 IAM 依來源系統組成完整連結。';
