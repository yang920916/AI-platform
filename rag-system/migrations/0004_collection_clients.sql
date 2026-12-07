-- =============================================================================
-- rag-system migration 0004: collection_clients（RAG知識庫部門權限管理企劃書
-- V0.4 §3.5）。0003 當時連同 permission_version 一起明確延後，理由是
-- 「兩者都只服務 meeting-system 代理查詢，沒有呼叫端就不先建」；Phase 4
-- 就是那個呼叫端，所以這次補上 collection_clients。permission_version
-- 繼續延後：這個欄位唯一的用途是離線快取的失效判斷，而 Phase 4 的設計
-- 明確不做任何跨請求的授權快取（assertion本身5分鐘短效、每次真實查詢都
-- 重新查DB判斷ACL），沒有快取就沒有東西需要靠它失效，繼續比照同一個原則
-- 延後。
--
-- collections.system 是來源/鏡像語意（誰建立這筆知識），collection_clients
-- 是消費語意（哪些子系統可以代表自己的登入使用者查詢）——兩者刻意分開，
-- 否則 meeting-system 永遠無法查詢 rag-system 原生建立的 collection
-- （require_system_key 解析出的 system 字面值是今天 /v1/collections/{key}/
-- {query,status} 唯一的租戶過濾依據，meeting-system 的 X-System-Key 永遠
-- 解析成 "meeting-system"，不可能匹配到 system="rag-system" 的 native
-- collection）。通過這張表只代表「這個子系統有資格」，仍須通過
-- permissions.can_view() 的個人/部門 ACL 才能真的看到內容（§4.4）。
-- =============================================================================

CREATE TABLE rag_system.collection_clients (
    collection_id  uuid NOT NULL REFERENCES rag_system.collections(id) ON DELETE CASCADE,
    client_system  text NOT NULL,
    granted_by     text NOT NULL,
    granted_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (collection_id, client_system)
);

COMMENT ON TABLE rag_system.collection_clients IS
    '哪些子系統（X-System-Key/assertion azp 解析出的 client_system）可以透過 /v1/me/* 代表自己的登入使用者查詢這個 collection；只是資格門檻，仍須另外通過 permissions.can_view() 的個人/部門 ACL';
COMMENT ON COLUMN rag_system.collection_clients.granted_by IS
    '操作當下管理者的subject_id，或mirror自動授予時的固定字串"system:auto_mirror"（稽核用）';
