-- =============================================================================
-- rag-system migration 0009: 多知識庫查詢（POST /v1/me/query）的稽核欄位。
--
-- - decision 多兩個值：
--     no_answer      有可查的知識庫，但沒有任何片段達到相關度門檻（呼叫端應
--                    轉人工／回「沒有相關資料」，不要硬湊答案）
--     no_collections 範圍內沒有任何這個使用者看得到、且該子系統有資格查詢的
--                    知識庫
-- - collections_searched / top_score：一次查詢實際搜了幾個知識庫、最高相關度
--   是多少。top_score 是校準相關度門檻、以及之後找「知識缺口」的依據；仍然
--   不記錄查詢內容與片段內容（見 0005 的 table comment）。
-- =============================================================================

DO $$
DECLARE
    existing record;
BEGIN
    FOR existing IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'rag_system.query_audit_log'::regclass
          AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%decision%'
    LOOP
        EXECUTE format('ALTER TABLE rag_system.query_audit_log DROP CONSTRAINT %I', existing.conname);
    END LOOP;
END
$$;

ALTER TABLE rag_system.query_audit_log
    ADD CONSTRAINT query_audit_log_decision_check
    CHECK (decision IN (
        'allowed', 'denied_client', 'denied_acl', 'denied_assertion',
        'not_ready', 'error', 'no_answer', 'no_collections'
    ));

ALTER TABLE rag_system.query_audit_log
    ADD COLUMN collections_searched integer,
    ADD COLUMN top_score double precision;

COMMENT ON COLUMN rag_system.query_audit_log.collections_searched IS
    '多知識庫查詢實際搜尋的知識庫數（單一知識庫查詢為 NULL）';
COMMENT ON COLUMN rag_system.query_audit_log.top_score IS
    '這次查詢所有片段中的最高相關度（門檻過濾之前）；用來校準 min_score，不含任何內容';
