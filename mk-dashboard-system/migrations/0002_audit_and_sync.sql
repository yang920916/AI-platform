-- 第二期：操作紀錄、多人同步（修訂號）、最後修改者名稱。
--
-- 操作紀錄（audit_log）一旦寫入，任何人都不能修改或手動刪除：應用程式帳號只有新增與讀取的權限，
-- 唯一的刪除管道是下面的 purge_audit_log()，它只會刪除超過一年的紀錄，由系統每天自動呼叫。

-- 最後修改者在修改當下的顯示名稱（updated_by 是帳號）：畫面上直接顯示，不必再去對照人員名單。
ALTER TABLE __SCHEMA__.projects ADD COLUMN updated_by_name text;
ALTER TABLE __SCHEMA__.tasks ADD COLUMN updated_by_name text;
ALTER TABLE __SCHEMA__.responsibility_profiles ADD COLUMN updated_by_name text;
COMMENT ON COLUMN __SCHEMA__.projects.updated_by_name IS '最後修改者在修改當下的顯示名稱（updated_by 是帳號）。';
COMMENT ON COLUMN __SCHEMA__.tasks.updated_by_name IS '最後修改者在修改當下的顯示名稱（updated_by 是帳號）。';
COMMENT ON COLUMN __SCHEMA__.responsibility_profiles.updated_by_name IS '最後修改者在修改當下的顯示名稱（updated_by 是帳號）。';

-- 修訂號：每次有資料真的被修改就加一。畫面定時只問這一個數字，沒變就不重新載入。
CREATE TABLE __SCHEMA__.sync_state (
    id          boolean PRIMARY KEY DEFAULT true CHECK (id),
    revision    bigint NOT NULL DEFAULT 0,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
INSERT INTO __SCHEMA__.sync_state (id) VALUES (true);
COMMENT ON TABLE __SCHEMA__.sync_state IS '資料修訂號（只有一列）。有人修改資料就加一，畫面靠它知道要不要重新載入。';
REVOKE INSERT, DELETE ON __SCHEMA__.sync_state FROM __SVC_ROLE__;

-- 操作紀錄：誰、何時、對什麼資料、做了什麼、改了哪些欄位（含修改前後的內容）。
CREATE TABLE __SCHEMA__.audit_log (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at     timestamptz NOT NULL DEFAULT now(),
    batch_id        uuid NOT NULL,
    actor_username  text NOT NULL,
    actor_name      text NOT NULL DEFAULT '',
    action          text NOT NULL CHECK (action IN ('create', 'update', 'delete', 'import')),
    entity          text NOT NULL CHECK (entity IN ('role', 'member', 'project', 'task', 'responsibility', 'system')),
    entity_id       text NOT NULL DEFAULT '',
    entity_label    text NOT NULL DEFAULT '',
    entity_version  integer,
    project_name    text NOT NULL DEFAULT '',
    changes         jsonb NOT NULL DEFAULT '[]'::jsonb
);
COMMENT ON TABLE __SCHEMA__.audit_log IS '操作紀錄：誰、何時、改了什麼（含修改前後內容）。只能新增與讀取，超過一年的紀錄由 purge_audit_log() 自動清除。';
COMMENT ON COLUMN __SCHEMA__.audit_log.batch_id IS '同一次儲存送出的變更共用同一個編號。';
COMMENT ON COLUMN __SCHEMA__.audit_log.entity_version IS '這次修改之後該筆資料的版本號（沒有版本號的資料為空）。';
COMMENT ON COLUMN __SCHEMA__.audit_log.project_name IS '任務與行程所屬的專案名稱，方便依專案篩選。';
COMMENT ON COLUMN __SCHEMA__.audit_log.changes IS '欄位變更清單，格式 [{"field": 欄位, "before": 修改前, "after": 修改後}, …]；新增時沒有 before，刪除時沒有 after。';
CREATE INDEX audit_log_time_idx ON __SCHEMA__.audit_log (occurred_at DESC, id DESC);
CREATE INDEX audit_log_entity_idx ON __SCHEMA__.audit_log (entity, entity_id, id DESC);
-- 預設權限會把新資料表的修改與刪除權限也給應用程式帳號，這裡收回：只能新增與讀取。
REVOKE UPDATE, DELETE, TRUNCATE ON __SCHEMA__.audit_log FROM __SVC_ROLE__;

-- 唯一的刪除管道：只刪除超過一年的紀錄，保留期限寫死在這裡，呼叫端不能縮短。
-- SECURITY DEFINER：以資料表擁有者（建立 migration 的管理帳號）的權限執行，應用程式帳號只有執行權。
CREATE FUNCTION __SCHEMA__.purge_audit_log() RETURNS bigint
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, __SCHEMA__
AS $$
DECLARE
    removed bigint;
BEGIN
    DELETE FROM __SCHEMA__.audit_log WHERE occurred_at < now() - interval '1 year';
    GET DIAGNOSTICS removed = ROW_COUNT;
    RETURN removed;
END
$$;
REVOKE ALL ON FUNCTION __SCHEMA__.purge_audit_log() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION __SCHEMA__.purge_audit_log() TO __SVC_ROLE__;
COMMENT ON FUNCTION __SCHEMA__.purge_audit_log() IS '刪除超過一年的操作紀錄，回傳刪除筆數。保留期限固定，不接受參數。';
