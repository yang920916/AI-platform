-- Migration 0013：上傳企劃書，卡片自動新增代辦事項（企劃書 V2-S3）。
--
-- 規則（見《管理部TODO系統控管板與版本交接企劃書》第零章）：企劃書的每個階段在系統的卡片上是一份大代辦事項（待辦清單，
-- 名稱「【簡稱】V#-S# 階段名稱」），底下的項目是小事項（「V#-S#-## 事項說明」）。上傳或更新企劃書時，系統只新增、不刪不改不勾。
--
-- 這份 migration 新增兩樣東西：
--   1. 待辦清單與待辦項目上「由系統依企劃書新增」的標記（誰上傳、什麼時候、哪個來源），畫面照這個標示；
--      人工建立的清單與項目這幾欄是空的。
--   2. plan_sync_sources：這張卡片上每一個企劃書來源（一個附件或卡片說明）最近一次讀取的結果——新增了什麼、沒有新增、
--      讀不到的原因、文件與卡片不同的地方；卡片的畫面照這個說明（讀不到不是默默略過）。每個來源只留最近一次，
--      「新增了什麼」的永久紀錄在卡片活動與歷史紀錄（kind＝plan_auto_added）。

ALTER TABLE __SCHEMA__.checklists
    ADD COLUMN auto_added_at timestamptz,
    ADD COLUMN auto_added_by text NOT NULL DEFAULT '',
    ADD COLUMN auto_source   text NOT NULL DEFAULT '';

ALTER TABLE __SCHEMA__.checklist_items
    ADD COLUMN auto_added_at timestamptz,
    ADD COLUMN auto_added_by text NOT NULL DEFAULT '',
    ADD COLUMN auto_source   text NOT NULL DEFAULT '';

COMMENT ON COLUMN __SCHEMA__.checklists.auto_added_at IS '不是 NULL＝這份待辦清單是上傳企劃書時由系統自動新增的（企劃書 V2-S3）；人工建立的是 NULL。';
COMMENT ON COLUMN __SCHEMA__.checklist_items.auto_added_at IS '不是 NULL＝這個待辦項目是上傳企劃書時由系統自動新增的；人工建立的是 NULL。';

CREATE TABLE __SCHEMA__.plan_sync_sources (
    id            bigserial PRIMARY KEY,
    card_id       bigint NOT NULL REFERENCES __SCHEMA__.cards(id) ON DELETE CASCADE,
    -- 'description'＝卡片說明；'attachment:<編號>'＝某個附件
    source_key    text NOT NULL CHECK (source_key = 'description' OR source_key ~ '^attachment:[0-9]+$'),
    attachment_id bigint REFERENCES __SCHEMA__.attachments(id) ON DELETE CASCADE,
    label         text NOT NULL CHECK (char_length(label) BETWEEN 1 AND 300),
    -- added＝新增了代辦事項；unchanged＝文件上的卡片都已經有了；unreadable＝附件讀不了；unnumbered＝沒有簡稱或沒有編號；
    -- no_system＝這張卡片對不到任何系統；error＝讀取時發生未預期的錯誤
    outcome       text NOT NULL CHECK (outcome IN ('added', 'unchanged', 'unreadable', 'unnumbered', 'no_system', 'error')),
    reason        text NOT NULL DEFAULT '',
    shortname     text NOT NULL DEFAULT '',
    systems       jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(systems) = 'array'),
    stage_count   integer NOT NULL DEFAULT 0,
    item_count    integer NOT NULL DEFAULT 0,
    added_stages  jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(added_stages) = 'array'),
    added_items   integer NOT NULL DEFAULT 0,
    notices       jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(notices) = 'array'),
    run_by        text NOT NULL DEFAULT '',
    run_by_name   text NOT NULL DEFAULT '',
    run_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (card_id, source_key)
);
CREATE INDEX idx_plan_sync_sources_card ON __SCHEMA__.plan_sync_sources (card_id);

COMMENT ON TABLE __SCHEMA__.plan_sync_sources IS '卡片上每個企劃書來源（附件或卡片說明）最近一次讀取的結果：新增了什麼、沒有新增、讀不到的原因、文件與卡片不同的地方。每個來源一列，只留最近一次。';
