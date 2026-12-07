-- =============================================================================
-- rag-system migration 0002: write_mode + origin_ref (Phase 2b Slice 2 反向
-- 寫入代理需要的兩個欄位)。
--
-- write_mode：'native'（rag-system 自己直接管理，目前沒有任何呼叫端）或
-- 'proxied'（寫入請求要轉發給來源系統自己的內部 API，rag-system 不直接
-- 改自己的 documents/chunks 表）。既有 collections 全部先前只有
-- meeting-system 在推送，一律回填成 'proxied'；新的 native collection
-- 要等未來真的有這種使用情境才會出現。
--
-- origin_ref：來源系統自己認得的原始識別碼（meeting-system 這裡是
-- workspace 名稱，例如「示範」）。rag-system 資料庫只存得到
-- collection_key（workspace 名稱的 slug+sha256 雜湊，單向、已凍結、不能
-- 逆推回原始名稱），但要呼叫來源系統的反向寫入 API 就非得知道原始名稱
-- 不可，所以另外存一份，跟 collection_key 的雜湊規則完全獨立。
-- =============================================================================

ALTER TABLE rag_system.collections
    ADD COLUMN write_mode text NOT NULL DEFAULT 'native' CHECK (write_mode IN ('native', 'proxied')),
    ADD COLUMN origin_ref text;

COMMENT ON COLUMN rag_system.collections.write_mode IS '''native''=rag-system自己管理（目前沒有實際使用情境）；''proxied''=寫入要轉發給來源系統自己的內部API，rag-system不直接改documents/chunks表';
COMMENT ON COLUMN rag_system.collections.origin_ref IS '來源系統自己認得的原始識別碼（meeting-system是workspace名稱），只給反向寫入代理呼叫來源系統API用，跟collection_key的雜湊規則完全獨立';

UPDATE rag_system.collections SET write_mode = 'proxied' WHERE system = 'meeting-system';
