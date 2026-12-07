-- Migration 0010：管理部知識庫與每日自動學習（第四階段）。
--
--   knowledge_settings     學習設定（只有一列）：每日自動學習開關（預設關：初次學習驗收完才開）、每天幾點跑、排除的看板。
--   knowledge_entries      知識條目的正本：每一條只講一件事（系統／專案目前的狀態、功能的改變、附件整理出的知識、名詞、
--                          月報寫法、管理部的人與職責）。正本在這裡，整份推送到 RAG 的「管理部知識庫」；管理者在 RAG 修改、停用、
--                          刪除時，RAG 呼叫回本系統更新這裡（managed 記下「管理者整理過」，之後的自動學習不會蓋掉）。
--                          刪除只是標記（state=deleted）：留著才知道「管理者刪掉的不要再學回來」。
--   knowledge_runs         每一次學習（每日、初次、立即學習、最終版學習）：涵蓋的內容時間範圍、進度、各種結果的數量、RAG 推送結果。
--   knowledge_run_items    學習紀錄的明細：新增、更新、合併、略過、移除、丟掉（連同原因）、以及管理者在 RAG 做的整理。
--   knowledge_attachments  已經學過的附件（內容雜湊）：同一個附件內容沒變就不重複學；讀不出來的也記下原因。
--   knowledge_rag_state    推送到 RAG 的狀態（只有一列）：世代編號、上次結果、還有沒有東西沒送出去（RAG 暫時連不上時留著，之後補送）。
--
-- 資料庫帳號不能刪除或清空這些資料表（紀錄只增不刪）；內容之後怎麼被整理，都看得到。

CREATE TABLE __SCHEMA__.knowledge_settings (
    singleton          boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    enabled            boolean NOT NULL DEFAULT false,
    run_time           text NOT NULL DEFAULT '18:00' CHECK (run_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
    excluded_board_ids jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(excluded_board_ids) = 'array'),
    initial_done_at    timestamptz,
    updated_at         timestamptz NOT NULL DEFAULT now(),
    updated_by         text NOT NULL DEFAULT ''
);
INSERT INTO __SCHEMA__.knowledge_settings (singleton) VALUES (true);

CREATE TABLE __SCHEMA__.knowledge_runs (
    id               bigserial PRIMARY KEY,
    -- daily＝每日自動學習；initial＝初次學習；manual＝立即學習；report＝最終版學習。
    kind             text NOT NULL CHECK (kind IN ('daily', 'initial', 'manual', 'report')),
    status           text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed', 'skipped', 'interrupted')),
    progress         integer NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    step             text NOT NULL DEFAULT '',
    error            text NOT NULL DEFAULT '',
    -- 這次學習涵蓋的內容時間範圍：下一次從上一次成功的 window_end 接著學，所以哪天失敗了，隔天自然補上，不會漏。
    window_start     timestamptz,
    window_end       timestamptz,
    -- schedule＝排程自動；user＝管理部按的。report 類的 source_ref 是「月份#最終版序號」。
    trigger          text NOT NULL DEFAULT 'user' CHECK (trigger IN ('schedule', 'user')),
    source_ref       text NOT NULL DEFAULT '',
    created_by       text NOT NULL DEFAULT 'system',
    created_by_name  text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT now(),
    started_at       timestamptz,
    finished_at      timestamptz,
    cards_seen       integer NOT NULL DEFAULT 0,
    comments_seen    integer NOT NULL DEFAULT 0,
    attachments_seen integer NOT NULL DEFAULT 0,
    added            integer NOT NULL DEFAULT 0,
    updated          integer NOT NULL DEFAULT 0,
    merged           integer NOT NULL DEFAULT 0,
    skipped          integer NOT NULL DEFAULT 0,
    removed          integer NOT NULL DEFAULT 0,
    dropped          integer NOT NULL DEFAULT 0,
    -- ''＝沒有要推送；pushed＝已推送；pending＝推送失敗、之後補送；disabled＝沒設定 RAG。
    rag_status       text NOT NULL DEFAULT '' CHECK (rag_status IN ('', 'pushed', 'pending', 'disabled')),
    rag_generation   integer,
    rag_error        text NOT NULL DEFAULT '',
    queue_case_id    text,
    queue_priority   integer
);
CREATE INDEX idx_knowledge_runs_created ON __SCHEMA__.knowledge_runs (id DESC);
-- 一次只會有一個學習工作排隊或進行中（與月報底稿一樣，LLM 很吃資源，其他的依序做）。
CREATE UNIQUE INDEX uq_knowledge_runs_active ON __SCHEMA__.knowledge_runs ((true)) WHERE status IN ('queued', 'running');

CREATE TABLE __SCHEMA__.knowledge_entries (
    id          bigserial PRIMARY KEY,
    -- status＝系統／專案目前的狀態；change＝功能的改變；attachment＝附件整理出的知識；term＝名詞；
    -- style＝月報寫法；people＝管理部的人與職責。
    kind        text NOT NULL CHECK (kind IN ('status', 'change', 'attachment', 'term', 'style', 'people')),
    -- 系統、專案、功能或名詞本身的名稱：自動學習靠它判斷「這是同一件事」（同一件事只更新原條目、不再新增）。
    subject     text NOT NULL DEFAULT '' CHECK (char_length(subject) <= 120),
    title       text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 1 AND 200),
    body        text NOT NULL CHECK (char_length(btrim(body)) BETWEEN 1 AND 4000),
    -- active＝使用中；disabled＝管理者停用（不推送、不被學回來）；removed＝來源卡片已刪除而自動移除；deleted＝管理者刪除（留著標記）。
    state       text NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'disabled', 'removed', 'deleted')),
    -- auto＝自動學習產生、沒人動過；edited＝管理者改過（自動學習不再蓋掉）；created＝管理者自己新增的。
    managed     text NOT NULL DEFAULT 'auto' CHECK (managed IN ('auto', 'edited', 'created')),
    -- 來源：[{"t":"card","id":12,"label":"…"}, {"t":"comment","id":5,"card":12}, {"t":"attachment","id":3,"card":12,"name":"…"}, {"t":"report","month":"2026-11","version":2}]
    sources     jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(sources) = 'array'),
    note        text NOT NULL DEFAULT '' CHECK (char_length(note) <= 1000),
    revision    integer NOT NULL DEFAULT 1,
    created_at  timestamptz NOT NULL DEFAULT now(),
    created_run bigint REFERENCES __SCHEMA__.knowledge_runs(id),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    updated_run bigint REFERENCES __SCHEMA__.knowledge_runs(id),
    updated_by  text NOT NULL DEFAULT 'system'
);
CREATE INDEX idx_knowledge_entries_kind ON __SCHEMA__.knowledge_entries (kind, state);
CREATE INDEX idx_knowledge_entries_subject ON __SCHEMA__.knowledge_entries (lower(subject));

CREATE TABLE __SCHEMA__.knowledge_run_items (
    id          bigserial PRIMARY KEY,
    -- 管理者在 RAG 做的整理沒有對應的學習工作：run_id 是空的。
    run_id      bigint REFERENCES __SCHEMA__.knowledge_runs(id),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    entry_id    bigint REFERENCES __SCHEMA__.knowledge_entries(id),
    action      text NOT NULL CHECK (action IN (
        'added', 'updated', 'merged', 'skipped', 'removed', 'dropped',
        'admin_created', 'admin_edited', 'admin_disabled', 'admin_enabled', 'admin_deleted')),
    kind        text NOT NULL DEFAULT '',
    title       text NOT NULL DEFAULT '',
    reason      text NOT NULL DEFAULT '',
    before      text NOT NULL DEFAULT '',
    after       text NOT NULL DEFAULT '',
    sources     jsonb NOT NULL DEFAULT '[]'::jsonb,
    actor       text NOT NULL DEFAULT 'system'
);
CREATE INDEX idx_knowledge_run_items_run ON __SCHEMA__.knowledge_run_items (run_id, id);
CREATE INDEX idx_knowledge_run_items_time ON __SCHEMA__.knowledge_run_items (occurred_at DESC);
CREATE INDEX idx_knowledge_run_items_entry ON __SCHEMA__.knowledge_run_items (entry_id);

CREATE TABLE __SCHEMA__.knowledge_attachments (
    attachment_id bigint PRIMARY KEY REFERENCES __SCHEMA__.attachments(id) ON DELETE CASCADE,
    content_sha256 text NOT NULL,
    -- learned＝已整理；skipped＝讀不出來、太大、加密、圖片或掃描檔等（reason 寫明原因）。
    status        text NOT NULL CHECK (status IN ('learned', 'skipped')),
    reason        text NOT NULL DEFAULT '',
    chars         integer NOT NULL DEFAULT 0,
    learned_at    timestamptz NOT NULL DEFAULT now(),
    run_id        bigint REFERENCES __SCHEMA__.knowledge_runs(id)
);

CREATE TABLE __SCHEMA__.knowledge_rag_state (
    singleton            boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    last_generation      integer NOT NULL DEFAULT 0,
    last_manifest_sha256 text NOT NULL DEFAULT '',
    pending              boolean NOT NULL DEFAULT false,
    last_push_at         timestamptz,
    last_ok_at           timestamptz,
    last_error           text NOT NULL DEFAULT ''
);
INSERT INTO __SCHEMA__.knowledge_rag_state (singleton) VALUES (true);

-- 紀錄只增不刪：應用程式帳號不能刪除或清空這些資料表（附件快取跟著附件被刪時由資料庫連帶清掉，不在此限）。
REVOKE DELETE, TRUNCATE ON __SCHEMA__.knowledge_settings, __SCHEMA__.knowledge_runs, __SCHEMA__.knowledge_entries,
    __SCHEMA__.knowledge_run_items, __SCHEMA__.knowledge_rag_state FROM __SVC_ROLE__;
REVOKE TRUNCATE ON __SCHEMA__.knowledge_attachments FROM __SVC_ROLE__;

COMMENT ON TABLE __SCHEMA__.knowledge_entries IS '管理部知識庫的條目正本；整份推送到 RAG，管理者在 RAG 的整理回送到這裡（managed／state）。';
COMMENT ON TABLE __SCHEMA__.knowledge_runs IS '每一次學習：涵蓋的內容時間範圍（下一次從這裡接著學）、進度、結果數量與 RAG 推送結果。';
COMMENT ON TABLE __SCHEMA__.knowledge_run_items IS '學習紀錄的明細（新增、更新、合併、略過、移除、丟掉與原因，以及管理者的整理）。';
COMMENT ON COLUMN __SCHEMA__.knowledge_entries.state IS 'deleted 只是標記：留著才知道管理者刪掉的不要再學回來。';
