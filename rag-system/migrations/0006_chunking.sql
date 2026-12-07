-- =============================================================================
-- rag-system migration 0006: 長文件地基。
--
-- 1. documents.chunking_strategy 不再鎖死在 'none'：新增 'heading-v1'（依標題
--    結構切塊，backend/chunker.py）。'none' 保留給 meeting-system 的原子記錄。
-- 2. chunks.heading_path：這個 chunk 所屬的標題路徑（根→葉），給檢索結果顯示
--    出處用；'none' 策略的 chunk 為空陣列。
-- 3. collection_generations 新增非同步建索引需要的三個欄位。刻意不建
--    0001 當初設計的 embedding_jobs 表：Phase A 已經把 chunks 寫進 DB、
--    「哪些 chunk 還沒有 embedding_cache 列」本身就是可推導的待辦清單，
--    再多一張以內容為主鍵的 job 表只是重複記帳。generation 本身就是工作單位：
--      deferred     — 呼叫端同意非同步（allow_async）且未命中數超過門檻，
--                     由 index_worker 負責完成，而不是呼叫端重送。
--      locked_until — worker 租約（避免多個 worker 重複處理、當機後可回收）。
--      attempts     — 暫時性失敗的重試次數，超過上限標 failed。
-- =============================================================================

-- 0001 的 CHECK 是欄位內嵌、由 Postgres 自動命名；依定義而非名稱找出來丟掉，
-- 避免寫死一個自動產生的名稱。
DO $$
DECLARE
    existing record;
BEGIN
    FOR existing IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'rag_system.documents'::regclass
          AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%chunking_strategy%'
    LOOP
        EXECUTE format('ALTER TABLE rag_system.documents DROP CONSTRAINT %I', existing.conname);
    END LOOP;
END
$$;

ALTER TABLE rag_system.documents
    ADD CONSTRAINT documents_chunking_strategy_check
    CHECK (chunking_strategy IN ('none', 'heading-v1'));

COMMENT ON COLUMN rag_system.documents.chunking_strategy IS
    'none=整份文件就是一個 chunk（meeting-system 的原子記錄）；heading-v1=依標題結構切塊（backend/chunker.py），正文超過目標長度才會真的切成多個 chunk';

ALTER TABLE rag_system.chunks
    ADD COLUMN heading_path text[] NOT NULL DEFAULT '{}';

COMMENT ON COLUMN rag_system.chunks.heading_path IS
    '這個 chunk 所屬的標題路徑（根→葉，含文件標題）；none 策略或單一 chunk 的文件只有文件標題或為空陣列';

ALTER TABLE rag_system.collection_generations
    ADD COLUMN deferred     boolean NOT NULL DEFAULT false,
    ADD COLUMN locked_until timestamptz,
    ADD COLUMN attempts     int NOT NULL DEFAULT 0 CHECK (attempts >= 0);

COMMENT ON COLUMN rag_system.collection_generations.deferred IS
    'true=呼叫端允許非同步且未命中快取的 chunk 數超過門檻，由 index_worker 在背景完成；false=呼叫端同步等待（失敗時靠呼叫端重送 RESUME）';
COMMENT ON COLUMN rag_system.collection_generations.locked_until IS
    'index_worker 的租約到期時間；NULL 或已過期代表可被認領';

CREATE INDEX collection_generations_deferred_idx
    ON rag_system.collection_generations (accepted_at)
    WHERE status = 'indexing' AND deferred;
