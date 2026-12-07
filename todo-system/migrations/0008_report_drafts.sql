-- Migration 0008：LLM 月報草稿（第三階段）。
--
--   report_settings  月報的寫法設定（只有一列）：團隊名稱（標題用）、計畫主軸清單（草稿依主軸歸類、寫成「主軸表」）、
--                    系統清單（寫「新系統與流程改善」表時的提示）。預設值取自管理部現行月報的主軸與系統。
--   report_jobs      產生草稿的背景工作：排隊／進行中／完成／失敗／中斷，進度與目前步驟。服務重啟時還在排隊或進行中的
--                    工作一律標成「中斷」（畫面顯示「狀態已中斷」），不會假裝還在跑。
--   report_drafts    草稿的每一個版本：LLM 產生的是一版、人修改存檔又是一版，**內容一寫入就不再改**
--                    （資料庫層只開放修改定稿欄位），所以每次產生與修改都留得住；定稿只是在某一版標上定稿時間。
--
-- LLM 只會收到整理好的紀錄文字，不會直接連資料庫；它寫出來的每一段都帶「依據」（本月哪幾張卡片），
-- 沒有依據或沒把握的標成「待確認」，由人看過才定稿。草稿永遠不會自動寄出或發佈。

CREATE TABLE __SCHEMA__.report_settings (
    singleton  boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    team_name  text NOT NULL DEFAULT '數位轉型專案小組' CHECK (char_length(btrim(team_name)) BETWEEN 1 AND 40),
    axes       jsonb NOT NULL DEFAULT '["AI 使用效益量化", "新系統與流程改善", "AI 跨部門推動", "資訊安全", "權責治理與跨部門協作", "地端 AI／知識庫與開發資源", "新血與人才導入"]'::jsonb
               CHECK (jsonb_typeof(axes) = 'array' AND jsonb_array_length(axes) BETWEEN 1 AND 12),
    systems    jsonb NOT NULL DEFAULT '["AI 會議整理系統", "去識別化系統", "行事曆功能", "CRM", "EduTrack", "需求提報系統"]'::jsonb
               CHECK (jsonb_typeof(systems) = 'array' AND jsonb_array_length(systems) <= 30),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text NOT NULL DEFAULT ''
);
INSERT INTO __SCHEMA__.report_settings (singleton) VALUES (true);

CREATE TABLE __SCHEMA__.report_jobs (
    id               bigserial PRIMARY KEY,
    month            date NOT NULL CHECK (EXTRACT(day FROM month) = 1),
    status           text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed', 'interrupted')),
    progress         integer NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    step             text NOT NULL DEFAULT '',
    error            text NOT NULL DEFAULT '',
    created_by       text NOT NULL,
    created_by_name  text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT now(),
    started_at       timestamptz,
    finished_at      timestamptz,
    draft_version    integer,
    -- 向中央 IAM 領的排隊案件（與會議系統共用同一套排隊）；領不到不影響工作。
    queue_case_id    text,
    queue_priority   integer
);
CREATE INDEX idx_report_jobs_month ON __SCHEMA__.report_jobs (month, id DESC);
-- 同一個月同一時間只會有一個排隊中或進行中的工作。
CREATE UNIQUE INDEX uq_report_jobs_active ON __SCHEMA__.report_jobs (month) WHERE status IN ('queued', 'running');

CREATE TABLE __SCHEMA__.report_drafts (
    id              bigserial PRIMARY KEY,
    month           date NOT NULL CHECK (EXTRACT(day FROM month) = 1),
    version         integer NOT NULL CHECK (version >= 1),
    -- llm＝LLM 產生；manual＝人修改後存檔。
    source          text NOT NULL CHECK (source IN ('llm', 'manual')),
    content         jsonb NOT NULL,
    -- 依據：這份草稿引用到的卡片與它們本月的紀錄（內容寫入後不再改）。
    facts           jsonb NOT NULL DEFAULT '{}'::jsonb,
    model           text NOT NULL DEFAULT '',
    created_by      text NOT NULL,
    created_by_name text NOT NULL DEFAULT '',
    created_at      timestamptz NOT NULL DEFAULT now(),
    finalized_at    timestamptz,
    finalized_by    text,
    UNIQUE (month, version)
);

-- 草稿內容與版本只增不改：應用程式帳號只能新增、讀取，以及在某一版上標定稿（finalized_*）；不能刪。
REVOKE UPDATE, DELETE, TRUNCATE ON __SCHEMA__.report_drafts FROM __SVC_ROLE__;
GRANT UPDATE (finalized_at, finalized_by) ON __SCHEMA__.report_drafts TO __SVC_ROLE__;
REVOKE DELETE, TRUNCATE ON __SCHEMA__.report_jobs FROM __SVC_ROLE__;
REVOKE DELETE, TRUNCATE ON __SCHEMA__.report_settings FROM __SVC_ROLE__;

COMMENT ON TABLE __SCHEMA__.report_settings IS '月報寫法設定（只有一列）：團隊名稱、計畫主軸清單、系統清單。';
COMMENT ON TABLE __SCHEMA__.report_jobs IS '產生月報草稿的背景工作與進度；服務重啟時排隊／進行中的工作標成 interrupted。';
COMMENT ON TABLE __SCHEMA__.report_drafts IS '月報草稿的每一個版本（LLM 產生或人修改）；內容寫入後不再改，只能標定稿。';
COMMENT ON COLUMN __SCHEMA__.report_drafts.facts IS '草稿引用的卡片與本月紀錄（依據）；人修改存檔的版本沿用上一版的依據。';
