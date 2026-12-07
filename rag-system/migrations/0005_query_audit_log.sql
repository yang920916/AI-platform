-- =============================================================================
-- rag-system migration 0005: /v1/me/* 代理查詢的稽核紀錄（RAG知識庫部門權限
-- 管理企劃書 V0.4 §6.7）。選擇 DB table 而不是比照 meeting-system
-- admin_audit_logger.py 的純文字檔案——rag-system 的 compose.yaml 服務區塊
-- 沒有任何 volume mount（跟 meeting-system 不同，那邊特地為
-- admin_audit.log/rag_shadow_query.log 各掛一行），加檔案型 log 需要新增
-- volume 掛載；而 rag-system 本來就是 100% DB-backed（collections/
-- collection_generations/embedding_cache 全部在 Postgres），用 DB table
-- 延續這個服務自己已經建立的持久化慣例，不硬套另一個服務的慣例。
-- =============================================================================

CREATE TABLE rag_system.query_audit_log (
    id                       bigserial PRIMARY KEY,
    created_at               timestamptz NOT NULL DEFAULT now(),
    request_id               text,
    client_system            text NOT NULL,
    subject_id               text,
    department_snapshot      text,
    collection_id            uuid REFERENCES rag_system.collections(id) ON DELETE SET NULL,
    collection_key_snapshot  text,
    decision                 text NOT NULL
        CHECK (decision IN ('allowed', 'denied_client', 'denied_acl', 'denied_assertion', 'not_ready', 'error')),
    deny_reason              text,
    match_count              integer,
    query_ms                 double precision
);

CREATE INDEX idx_query_audit_log_created_at ON rag_system.query_audit_log (created_at);
CREATE INDEX idx_query_audit_log_subject ON rag_system.query_audit_log (subject_id);

COMMENT ON TABLE rag_system.query_audit_log IS
    '每一次 /v1/me/* 代理查詢的稽核紀錄（§6.7）：記決策與中繼資訊，不記 chunk 實際內容、不記 bearer token。collection_id 用 ON DELETE SET NULL（不是 CASCADE）：collection 被刪掉不該連帶抹掉它曾經被查過的稽核歷史，collection_key_snapshot 保留文字快照供事後追查。';
