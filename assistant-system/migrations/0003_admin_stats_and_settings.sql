-- 工具間助理 V1-S4-05／06／10：管理頁的統計與可調整的設定。
-- 這是 assistant-system 自己的 migration 管線；__SCHEMA__ 由 scripts/migrate.sh 套用前替換。
--
-- 統計只看「數字」：稽核表多三個欄位（首字時間、排隊等了多久、這次是不是失敗），仍然不含任何問題、回答或出處的文字。
-- 設定表只放管理頁能調整的幾個開關與數字，白名單寫死在 CHECK 裡；要新增可調整的項目就要新增 migration。

ALTER TABLE __SCHEMA__.query_audit
    ADD COLUMN first_token_ms integer CHECK (first_token_ms IS NULL OR first_token_ms >= 0),
    ADD COLUMN queue_ms       integer CHECK (queue_ms IS NULL OR queue_ms >= 0),
    ADD COLUMN failed         boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN __SCHEMA__.query_audit.first_token_ms IS '從送出到看到第一個字的毫秒數；沒有就是 NULL（例如查不到又關閉常識補充時不呼叫 AI）。';
COMMENT ON COLUMN __SCHEMA__.query_audit.queue_ms IS '「再想深入一點」排隊等了多久；沒排隊就是 NULL。';
COMMENT ON COLUMN __SCHEMA__.query_audit.failed IS 'AI 或系統出錯、沒有產生回答；知識庫暫時用不了但仍有回答不算失敗。';

CREATE TABLE __SCHEMA__.settings (
    key         text PRIMARY KEY CHECK (key IN (
        'paused', 'general_knowledge_enabled', 'deep_enabled', 'deep_max_concurrent', 'llm_model'
    )),
    value       jsonb NOT NULL,
    updated_by  uuid,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE __SCHEMA__.settings IS '管理頁調整過的設定（沒有這一筆就用環境變數的預設值）；只有管理者能改，沒有任何員工資料。';
