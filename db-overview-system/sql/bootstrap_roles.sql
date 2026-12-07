-- 資料庫總覽的兩組專用資料庫帳號。每次執行 migrate.sh 都會重跑（可重複執行），
-- 所以輪替密碼不需要新的 migration。
--
--   db_overview_svc      唯讀帳號：查目錄、讀「非敏感欄位」（欄位權限由
--                        scripts/sync_masking_grants.py 依遮罩政策授予）。
--                        連線層另設唯讀交易與查詢逾時；永遠不寫入。
--   db_overview_log_svc  紀錄帳號：只能對 db_overview.view_log 新增與讀取
--                        （權限在 migrations/0001_view_log.sql 授予）。
--
-- 密碼與帳號名稱用 session 設定傳入，避免把密碼寫進版本控制：
--   SET db_overview.viewer_password = '...';  SET db_overview.log_password = '...';
--   （選填）db_overview.viewer_role／db_overview.log_role，預設值如上。

DO $$
DECLARE
    viewer          text := coalesce(nullif(current_setting('db_overview.viewer_role', true), ''), 'db_overview_svc');
    logger          text := coalesce(nullif(current_setting('db_overview.log_role', true), ''), 'db_overview_log_svc');
    viewer_password text := coalesce(current_setting('db_overview.viewer_password', true), '');
    log_password    text := coalesce(current_setting('db_overview.log_password', true), '');
BEGIN
    IF viewer_password = '' OR log_password = '' THEN
        RAISE EXCEPTION 'db_overview.viewer_password 與 db_overview.log_password 都必須設定';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = viewer) THEN
        EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', viewer);
    END IF;
    EXECUTE format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', viewer, viewer_password);
    EXECUTE format('ALTER ROLE %I SET default_transaction_read_only = on', viewer);
    EXECUTE format('ALTER ROLE %I SET statement_timeout = %L', viewer, '5s');
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), viewer);

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = logger) THEN
        EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', logger);
    END IF;
    EXECUTE format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', logger, log_password);
    EXECUTE format('ALTER ROLE %I SET statement_timeout = %L', logger, '5s');
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), logger);
END
$$;
