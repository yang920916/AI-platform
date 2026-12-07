-- =============================================================================
-- rag-system migration 0010: 建議問題（工具間助理 V1-S6-01～08）。
--
-- 背景 worker 替「開放給工具間助理的知識庫」裡每份文件產生幾個「這份文件答得出來的
-- 問題」，產生後用 RAG 自己的檢索回頭查一次：查不到原文件的丟掉（所以只存通過的）。
--
-- - doc_suggestion_runs：每份文件處理過沒有（以文件內容雜湊判斷）。沒有這張表，
--   一份「沒有任何問題通過檢查」的文件會每輪都被重做。
-- - doc_suggestions：通過檢查的問題。讀取時一律 JOIN 目前 active generation 裡「同一份文件、
--   同一個內容雜湊」才算數，所以文件被改掉或刪掉的那一刻問題就不會再出現，不用等清理。
--
-- 不存任何員工輸入的文字；這裡只有系統自己產生的問題。
-- =============================================================================

CREATE TABLE rag_system.doc_suggestion_runs (
    collection_id  uuid NOT NULL REFERENCES rag_system.collections(id) ON DELETE CASCADE,
    external_ref   text NOT NULL,
    content_sha256 text NOT NULL CHECK (length(content_sha256) = 64),
    status         text NOT NULL CHECK (status IN ('done', 'failed')),
    attempts       int NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    kept_count     int NOT NULL DEFAULT 0 CHECK (kept_count >= 0),
    last_error     text,
    updated_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (collection_id, external_ref)
);

COMMENT ON TABLE rag_system.doc_suggestion_runs IS
    '建議問題的處理紀錄：每份文件一列，content_sha256 變了就代表文件改過、要重新產生；failed 且次數未滿會隔一段時間重試';

CREATE TABLE rag_system.doc_suggestions (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    collection_id  uuid NOT NULL REFERENCES rag_system.collections(id) ON DELETE CASCADE,
    external_ref   text NOT NULL,
    content_sha256 text NOT NULL CHECK (length(content_sha256) = 64),
    question       text NOT NULL CHECK (char_length(question) BETWEEN 4 AND 120),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (collection_id, external_ref, question)
);

CREATE INDEX doc_suggestions_doc_idx ON rag_system.doc_suggestions (collection_id, external_ref);

COMMENT ON TABLE rag_system.doc_suggestions IS
    '通過「回頭檢索查得到原文件」檢查的建議問題；讀取時要對得上 active generation 裡同一份文件同一個 content_sha256 才會出現';
