-- 工具間助理 V1-S3：本人可見的對話紀錄與不含內容的使用稽核。
-- 這是 assistant-system 自己的 migration 管線；__SCHEMA__ 與 __SVC_ROLE__
-- 由 scripts/migrate.sh 套用前替換。

CREATE TYPE __SCHEMA__.message_role AS ENUM ('user', 'assistant');
CREATE TYPE __SCHEMA__.answer_state AS ENUM ('grounded', 'partial', 'general', 'not_found', 'unavailable');

CREATE TABLE __SCHEMA__.conversations (
    id          uuid PRIMARY KEY,
    user_id     uuid NOT NULL,
    title       text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE __SCHEMA__.conversations IS '工具間助理的對話；每次查詢都必須同時以中央 IAM subject_id 過濾。';
COMMENT ON COLUMN __SCHEMA__.conversations.title IS '由第一個問題截短產生；資料庫總覽必須整欄遮罩。';
CREATE INDEX conversations_user_updated_idx
    ON __SCHEMA__.conversations (user_id, updated_at DESC, id DESC);
CREATE INDEX conversations_retention_idx ON __SCHEMA__.conversations (updated_at);

CREATE TABLE __SCHEMA__.messages (
    id               uuid PRIMARY KEY,
    conversation_id  uuid NOT NULL REFERENCES __SCHEMA__.conversations (id) ON DELETE CASCADE,
    role             __SCHEMA__.message_role NOT NULL,
    content          text NOT NULL CHECK (char_length(content) > 0),
    sources          jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(sources) = 'array'),
    state            __SCHEMA__.answer_state,
    deep             boolean NOT NULL DEFAULT false,
    processing       jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(processing) = 'object'),
    created_at       timestamptz NOT NULL DEFAULT now(),
    CHECK ((role = 'user' AND state IS NULL AND sources = '[]'::jsonb AND deep = false AND processing = '{}'::jsonb)
        OR role = 'assistant')
);
COMMENT ON TABLE __SCHEMA__.messages IS '問題、回答、出處與處理進度；刻意沒有 reasoning 欄位，思考過程永不保存。';
COMMENT ON COLUMN __SCHEMA__.messages.content IS '使用者問題或助理回答；資料庫總覽必須整欄遮罩。';
COMMENT ON COLUMN __SCHEMA__.messages.sources IS '回答引用的出處卡片；資料庫總覽必須整欄遮罩。';
COMMENT ON COLUMN __SCHEMA__.messages.processing IS '可顯示的處理步驟與耗時，不含問題、回答或思考過程。';
CREATE INDEX messages_conversation_created_idx
    ON __SCHEMA__.messages (conversation_id, created_at, id);

CREATE TABLE __SCHEMA__.query_audit (
    id                    bigserial PRIMARY KEY,
    user_id               uuid NOT NULL,
    conversation_id       uuid,
    occurred_at            timestamptz NOT NULL DEFAULT now(),
    collections_searched  integer NOT NULL DEFAULT 0 CHECK (collections_searched >= 0),
    state                  __SCHEMA__.answer_state NOT NULL,
    deep                   boolean NOT NULL DEFAULT false,
    duration_ms            integer NOT NULL DEFAULT 0 CHECK (duration_ms >= 0)
);
COMMENT ON TABLE __SCHEMA__.query_audit IS '只供統計的稽核：誰、何時、查了幾個知識庫、結果、是否深入與耗時；不含問題或回答文字。';
CREATE INDEX query_audit_occurred_idx ON __SCHEMA__.query_audit (occurred_at DESC);
CREATE INDEX query_audit_user_occurred_idx ON __SCHEMA__.query_audit (user_id, occurred_at DESC);
