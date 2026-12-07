-- Migration 0024：首頁/portal「SOS 求救站」新增「施工進度」小卡片，讓管理者
-- 可以直接在後台新增、編輯、刪除項目，使用者點進去就能看到目前正在著手、
-- 維護哪個系統的哪個部分。跟 iam.external_links（見 0012）一樣是全新的
-- 最小表，不併入既有表——這份清單的生命週期（新增→編輯→刪除）跟其他表都
-- 不一樣，沒有現成的表可以掛。時間欄位比照本檔案 0013 起的慣例用 BIGINT
-- （Unix epoch 秒數），不是 TIMESTAMPTZ，跟 central-iam 的 utc_now() 一致。

CREATE TABLE iam.progress_updates (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    system_name TEXT NOT NULL,
    detail      TEXT NOT NULL,
    created_at  BIGINT NOT NULL,
    updated_at  BIGINT NOT NULL,
    updated_by  UUID REFERENCES iam.users(id)
);

COMMENT ON TABLE iam.progress_updates IS '首頁/portal「SOS 求救站」的「施工進度」清單，管理者可新增/編輯/刪除，讓使用者知道目前正在著手、維護哪個系統的哪個部分；項目完成後由管理者手動刪除，不是自動過期。';
COMMENT ON COLUMN iam.progress_updates.system_name IS '正在著手／維護的系統或項目名稱，自由文字（不一定對應到 iam.clients，也可能是平台本身或尚未註冊的項目）。';
COMMENT ON COLUMN iam.progress_updates.detail IS '正在處理的部分／進度說明。';
COMMENT ON COLUMN iam.progress_updates.updated_by IS '最後新增/編輯此項目的管理者，僅供追蹤，不對一般使用者顯示。';

CREATE INDEX idx_iam_progress_updates_updated_at ON iam.progress_updates (updated_at DESC);
