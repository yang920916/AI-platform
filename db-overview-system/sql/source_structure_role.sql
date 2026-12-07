-- 「其他資料來源」資料庫（例如 CRM 自己的 Postgres）上的唯讀帳號，結構模式：
-- 只能連線、查目錄（有哪些資料表、欄位、關聯、約略筆數與容量），**不能讀任何資料表的內容**。
-- 唯一的例外是版本紀錄表 public.schema_migrations 的 filename 一欄（用來顯示結構版本）。
--
-- 可重複執行：重跑會把這個帳號的權限收回到上面這個狀態，也可以用來輪替密碼。
-- 用有權限的帳號（資料庫的超級使用者）執行，通常透過 scripts/provision_source.sh
-- 在資料庫容器裡執行，不需要管理密碼。
--
-- 參數用 session 設定傳入，避免把密碼寫進版本控制：
--   SET db_overview.viewer_password = '...';
--   （選填）SET db_overview.viewer_role = '...';   預設 db_overview_ro

DO $$
DECLARE
    viewer          text := coalesce(nullif(current_setting('db_overview.viewer_role', true), ''), 'db_overview_ro');
    viewer_password text := coalesce(current_setting('db_overview.viewer_password', true), '');
    schema_name     text;
BEGIN
    IF viewer_password = '' THEN
        RAISE EXCEPTION 'db_overview.viewer_password 必須設定';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = viewer) THEN
        EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', viewer);
    END IF;
    EXECUTE format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', viewer, viewer_password);
    EXECUTE format('ALTER ROLE %I SET default_transaction_read_only = on', viewer);
    EXECUTE format('ALTER ROLE %I SET statement_timeout = %L', viewer, '5s');
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), viewer);

    -- 結構模式：把所有資料表與序列的權限收回來，再只開 schema_migrations.filename。
    FOR schema_name IN
        SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\_%' AND nspname <> 'information_schema'
    LOOP
        EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM %I', schema_name, viewer);
        EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM %I', schema_name, viewer);
    END LOOP;

    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        EXECUTE format('GRANT SELECT (filename) ON public.schema_migrations TO %I', viewer);
    END IF;
END
$$;
