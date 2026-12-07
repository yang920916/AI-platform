-- =============================================================================
-- rag-system migration 0001: schema bootstrap + core Phase 1 tables.
--
-- SEPARATE, self-contained pipeline from database/migrations/ +
-- database/scripts/migrate.sh (shared by central-iam/pii-system/
-- edutrack-system). Applied only by rag-system/scripts/migrate.sh via the
-- "rag-migrate" compose service, tracked in this schema's OWN
-- rag_system.schema_migrations table (never public.schema_migrations). A
-- broken file here can only ever block rag-system itself.
--
-- Phase 1 scope: synchronous ingest path only (企劃書 §6.4 的「先求 Phase 1
-- 簡單」允許)。刻意不包含，避免沒人用的 schema：
--   - embedding_jobs (§6.3/§6.4 非同步路徑用，Phase 1 沒有東西會寫它)
--   - collections.write_mode (§6.6 Phase 2b 反向寫入代理才有意義)
--
-- gen_random_uuid()：PostgreSQL 13+ 內建函式，不需要額外 CREATE EXTENSION
-- pgcrypto —— 已確認 database/migrations/*.sql 對同一個 postgres:16 image
-- 呼叫了 11 次，repo 裡沒有任何地方裝過這個 extension。
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Schema + service role bootstrap。
--
-- 跟 database/bootstrap/service_roles.sql（被共用 migrate.sh 每次都無條件
-- 重跑一次，密碼輪替不需要新 migration）不同，這段是包在有 checksum 追蹤的
-- migration 裡，只會真的執行一次。之後要輪替 RAG_SYSTEM_DB_PASSWORD，要嘛
-- 手動下 ALTER ROLE，要嘛另外寫一支新的 tracked migration 去做——這是刻意
-- 接受的 Phase 1 簡化。
-- -----------------------------------------------------------------------------

CREATE SCHEMA IF NOT EXISTS rag_system;

COMMENT ON SCHEMA rag_system IS 'rag-system 子系統專用 schema，與 iam／pii／edutrack／queue 完全隔離';

SELECT format(
    'CREATE ROLE rag_system_svc LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION',
    :'rag_system_db_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rag_system_svc')
\gexec

SELECT format(
    'ALTER ROLE rag_system_svc WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION',
    :'rag_system_db_password'
)
\gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO rag_system_svc', current_database())
\gexec

-- 對稱性防禦：rag_system_svc 依 Postgres 預設拒絕姿態本來就不能碰其他
-- schema，下面幾行 REVOKE 目前都是 no-op，純粹比照
-- database/bootstrap/service_roles.sql 既有寫法，讓「這個角色不該碰哪些
-- schema」在這個檔案裡也讀得到。完全不修改 database/ 底下任何既有檔案。
REVOKE ALL ON SCHEMA rag_system FROM PUBLIC;
REVOKE ALL ON SCHEMA iam FROM rag_system_svc;
REVOKE ALL ON SCHEMA pii FROM rag_system_svc;
REVOKE ALL ON SCHEMA edutrack FROM rag_system_svc;
REVOKE ALL ON SCHEMA queue FROM rag_system_svc;

GRANT USAGE ON SCHEMA rag_system TO rag_system_svc;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA rag_system TO rag_system_svc;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA rag_system TO rag_system_svc;

ALTER DEFAULT PRIVILEGES FOR ROLE app_admin IN SCHEMA rag_system
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO rag_system_svc;
ALTER DEFAULT PRIVILEGES FOR ROLE app_admin IN SCHEMA rag_system
    GRANT USAGE, SELECT ON SEQUENCES TO rag_system_svc;

-- -----------------------------------------------------------------------------
-- collections：每個 (system, collection_key) 一列；generation 計數與
-- active_generation 指標的根。system 一律由 X-System-Key 解析得出。
-- -----------------------------------------------------------------------------

CREATE TABLE rag_system.collections (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    system               text NOT NULL,
    collection_key       text NOT NULL,
    received_generation  bigint NOT NULL DEFAULT 0 CHECK (received_generation >= 0),
    active_generation    bigint,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (system, collection_key),
    CHECK (active_generation IS NULL OR active_generation <= received_generation)
);

COMMENT ON TABLE  rag_system.collections IS '多租戶命名空間：每個呼叫端 system 底下的每個 collection 各一列';
COMMENT ON COLUMN rag_system.collections.system IS '呼叫端 system 名稱，一律由 X-System-Key 解析得出，絕不採信 request body／path 自報的值';
COMMENT ON COLUMN rag_system.collections.collection_key IS '呼叫端定義的、不可變的 URL-safe 邏輯命名空間（例如 meeting-system 的 workspace）';
COMMENT ON COLUMN rag_system.collections.received_generation IS '曾被接受（Phase A 交易已 commit）的最高 generation，可能尚未 ready／active';
COMMENT ON COLUMN rag_system.collections.active_generation IS '目前可查詢的 generation；NULL 代表尚無任何 generation 完成啟用';

-- -----------------------------------------------------------------------------
-- collection_generations：每個 generation 的處理狀態與 manifest。
-- -----------------------------------------------------------------------------

CREATE TABLE rag_system.collection_generations (
    collection_id      uuid NOT NULL REFERENCES rag_system.collections(id) ON DELETE CASCADE,
    generation         bigint NOT NULL CHECK (generation > 0),
    manifest_sha256    text NOT NULL CHECK (length(manifest_sha256) = 64),
    status             text NOT NULL
                       CHECK (status IN ('pending', 'indexing', 'ready', 'failed', 'superseded')),
    document_count     int NOT NULL CHECK (document_count >= 0),
    embedding_model    text NOT NULL,
    embedding_revision int NOT NULL CHECK (embedding_revision > 0),
    embedding_dim      int NOT NULL CHECK (embedding_dim > 0),
    error              text,
    accepted_at        timestamptz NOT NULL DEFAULT now(),
    completed_at       timestamptz,
    activated_at       timestamptz,
    PRIMARY KEY (collection_id, generation)
);

COMMENT ON TABLE  rag_system.collection_generations IS '每個 collection 每個 generation 的處理狀態、manifest hash 與 embedding profile；Phase 1 只會用到 indexing／ready／superseded，pending／failed 保留給未來非同步路徑';
COMMENT ON COLUMN rag_system.collection_generations.status IS 'indexing=Phase A 已commit、Phase B/C進行中；ready=所有chunk皆已在embedding_cache命中；superseded=已被更高generation取代；pending/failed為未來非同步路徑保留，Phase 1程式碼不寫入這兩種狀態';
COMMENT ON COLUMN rag_system.collection_generations.manifest_sha256 IS '伺服器依 canonical 文件集合重新計算的雜湊，不是 caller 傳來的原始值（caller 的值只用來比對驗證）';
COMMENT ON COLUMN rag_system.collection_generations.embedding_dim IS '這個 generation 使用的向量維度，來自部署設定 RAG_EMBEDDING_DIM，非執行期推斷值';
COMMENT ON COLUMN rag_system.collection_generations.activated_at IS '成為 active_generation 的時間；若被更高 generation 搶先啟用而直接標為 superseded，此欄位維持 NULL';

-- -----------------------------------------------------------------------------
-- documents：MVP 刻意讓 document 隸屬單一 generation，整批 snapshot 原子寫入。
-- -----------------------------------------------------------------------------

CREATE TABLE rag_system.documents (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    collection_id     uuid NOT NULL,
    generation        bigint NOT NULL,
    external_ref      text NOT NULL,
    content           text NOT NULL,
    content_sha256    text NOT NULL CHECK (length(content_sha256) = 64),
    metadata          jsonb NOT NULL DEFAULT '{}',
    chunking_strategy text NOT NULL DEFAULT 'none' CHECK (chunking_strategy = 'none'),
    chunking_version  text NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (collection_id, generation)
        REFERENCES rag_system.collection_generations(collection_id, generation) ON DELETE CASCADE,
    UNIQUE (collection_id, generation, external_ref)
);

CREATE INDEX documents_generation_idx ON rag_system.documents (collection_id, generation);

COMMENT ON TABLE  rag_system.documents IS 'MVP 刻意讓 document 隸屬單一 generation：同一個 external_ref 在新 generation 是全新一列，不是 UPDATE 既有列';
COMMENT ON COLUMN rag_system.documents.chunking_strategy IS 'Phase 1 固定 none（meeting-system 記錄是原子的）；CHECK 先鎖死這個值，之後要支援其他 chunking strategy 時需另發 migration 放寬並補上程式邏輯';
COMMENT ON COLUMN rag_system.documents.content_sha256 IS '伺服器重新計算 sha256(content) 後驗證與 caller 提供值一致；下游一律使用伺服器驗證過的這個值';

-- -----------------------------------------------------------------------------
-- embedding_cache：內容定址快取，與 collection／document／generation 完全無關。
-- 這是要正確實作的核心機制：編輯 1 筆記錄不可觸發整個 collection 重新 embed。
-- -----------------------------------------------------------------------------

CREATE TABLE rag_system.embedding_cache (
    content_sha256     text NOT NULL,
    embedding_model    text NOT NULL,
    embedding_revision int NOT NULL CHECK (embedding_revision > 0),
    embedding_dim      int NOT NULL CHECK (embedding_dim > 0),
    embedding          real[] NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    last_used_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (content_sha256, embedding_model, embedding_revision),
    CHECK (array_length(embedding, 1) = embedding_dim)
);

COMMENT ON TABLE  rag_system.embedding_cache IS '內容定址 embedding 快取：(content_sha256, embedding_model, embedding_revision) 相同即視為同一向量，不論來自哪個 collection、generation 或呼叫端 system；沒有 collection/system 欄位是刻意的，租戶隔離在 documents/chunks 層用 system+collection 強制';
COMMENT ON COLUMN rag_system.embedding_cache.last_used_at IS '保留給未來 retention/GC；Phase 1 不實作清理邏輯，此值目前只在寫入當下設定';

-- -----------------------------------------------------------------------------
-- chunks：不存向量，只存內容與「要用哪組向量」的指標。
-- -----------------------------------------------------------------------------

CREATE TABLE rag_system.chunks (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id        uuid NOT NULL REFERENCES rag_system.documents(id) ON DELETE CASCADE,
    chunk_index        int NOT NULL CHECK (chunk_index >= 0),
    content            text NOT NULL,
    content_sha256     text NOT NULL CHECK (length(content_sha256) = 64),
    chunking_version   text NOT NULL,
    embedding_model    text NOT NULL,
    embedding_revision int NOT NULL CHECK (embedding_revision > 0),
    created_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document_id, chunk_index, embedding_model, embedding_revision)
);

CREATE INDEX chunks_embedding_lookup_idx
    ON rag_system.chunks (content_sha256, embedding_model, embedding_revision);

COMMENT ON TABLE  rag_system.chunks IS 'Phase 1：chunking_strategy 固定 none，故每個 document 恰好一個 chunk（chunk_index=0），content／content_sha256 與其 document 完全相同；是否已算好向量要用 (content_sha256, embedding_model, embedding_revision) JOIN embedding_cache 才知道';
COMMENT ON COLUMN rag_system.chunks.content_sha256 IS 'Phase 1 恆等於 parent document 的 content_sha256（因 chunking_strategy=none）';
