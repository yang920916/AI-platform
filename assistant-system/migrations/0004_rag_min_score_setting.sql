-- 工具間助理 V1-S5-02：「查不到」的門檻（rag_min_score）可以在管理頁調整，校準回放之後直接套用，不用改 .env 重建。
-- 設定表的白名單寫在 CHECK 裡，所以加一個可調整的項目就要新增 migration（金鑰、網址仍然不可能被存進來）。

ALTER TABLE __SCHEMA__.settings
    DROP CONSTRAINT settings_key_check,
    ADD CONSTRAINT settings_key_check CHECK (key IN (
        'paused', 'general_knowledge_enabled', 'deep_enabled', 'deep_max_concurrent', 'llm_model', 'rag_min_score'
    ));
