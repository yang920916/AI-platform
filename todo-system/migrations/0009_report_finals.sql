-- Migration 0009：月報「底稿」可以刪除版本，以及「最終版繳交區」。
--
--   report_drafts 加上 deleted_at／deleted_by：LLM 產生的底稿不滿意可以刪掉那一版（軟刪除：畫面上看不到，
--                 資料庫裡仍留著，誰在什麼時候刪的查得到；版本號不會被重複使用）。內容欄位仍然只增不改。
--                 底稿從這一版起只是「參考用」，不再有「定稿」：定稿的概念改由下面的最終版繳交區承擔
--                 （finalized_at／finalized_by 兩個舊欄位保留不用，已套用過的 migration 不能改）。
--   report_finals 最終版繳交區：管理部把「手動修改後、真的要交出去的月報」（Word 檔）繳交進來，每一次繳交是一筆、
--                 只增不改；撤回只是標記（withdrawn_*），不刪。同一個月最新一筆沒被撤回的就是「目前的最終版」。
--                 檔案原樣保存，同時存一份抽出來的純文字，並記下是依哪一版底稿修改的（based_on_draft）——
--                 之後要把最終版寫進管理部專用知識庫（寫作方式、管理部的人與職責…）時，這一對「底稿 → 最終版」就是學習的材料。
--                 目前只保存，沒有任何自動學習或對外傳送。

ALTER TABLE __SCHEMA__.report_drafts ADD COLUMN deleted_at timestamptz;
ALTER TABLE __SCHEMA__.report_drafts ADD COLUMN deleted_by text;
GRANT UPDATE (deleted_at, deleted_by) ON __SCHEMA__.report_drafts TO __SVC_ROLE__;

CREATE TABLE __SCHEMA__.report_finals (
    id                bigserial PRIMARY KEY,
    month             date NOT NULL CHECK (EXTRACT(day FROM month) = 1),
    version           integer NOT NULL CHECK (version >= 1),
    filename          text NOT NULL CHECK (char_length(filename) BETWEEN 1 AND 200),
    content           bytea NOT NULL,
    size_bytes        integer NOT NULL CHECK (size_bytes >= 0),
    text_content      text NOT NULL DEFAULT '',
    note              text NOT NULL DEFAULT '' CHECK (char_length(note) <= 500),
    based_on_draft    integer,
    submitted_by      text NOT NULL,
    submitted_by_name text NOT NULL DEFAULT '',
    submitted_at      timestamptz NOT NULL DEFAULT now(),
    withdrawn_at      timestamptz,
    withdrawn_by      text,
    UNIQUE (month, version)
);
CREATE INDEX idx_report_finals_month ON __SCHEMA__.report_finals (month, version DESC);

-- 繳交的內容只增不改：應用程式帳號只能新增、讀取，以及在某一筆上標「撤回」；不能刪、不能改檔案或文字。
REVOKE UPDATE, DELETE, TRUNCATE ON __SCHEMA__.report_finals FROM __SVC_ROLE__;
GRANT UPDATE (withdrawn_at, withdrawn_by) ON __SCHEMA__.report_finals TO __SVC_ROLE__;

COMMENT ON TABLE __SCHEMA__.report_finals IS '月報最終版繳交區：每次繳交一筆（Word 檔＋抽出的文字），只增不改；撤回只標記。';
COMMENT ON COLUMN __SCHEMA__.report_finals.based_on_draft IS '這份最終版是依哪一版底稿修改的（report_drafts.version）；之後學習寫法時用來對照。';
COMMENT ON COLUMN __SCHEMA__.report_drafts.deleted_at IS '軟刪除：不滿意的底稿版本刪掉後畫面看不到，資料仍留著。';
