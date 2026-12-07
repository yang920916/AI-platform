-- MK_Dashboard 的專用資料庫帳號。每次執行 migrate.sh 都會重跑（可重複執行），
-- 所以輪替密碼不需要新的 migration。
--
--   mk_dashboard_svc  應用程式使用：只能讀寫 mk_dashboard 這個 schema 裡的資料表，
--                     不能改結構、不是超級使用者，也碰不到其他子系統的 schema。
--
-- 密碼與帳號名稱用 session 設定傳入，避免把密碼寫進版本控制：
--   SET mk_dashboard.svc_password = '...';
--   （選填）mk_dashboard.svc_role，預設 mk_dashboard_svc。
--   （選填）mk_dashboard.schema，預設 mk_dashboard。

DO $$
DECLARE
    svc          text := coalesce(nullif(current_setting('mk_dashboard.svc_role', true), ''), 'mk_dashboard_svc');
    target       text := coalesce(nullif(current_setting('mk_dashboard.schema', true), ''), 'mk_dashboard');
    svc_password text := coalesce(current_setting('mk_dashboard.svc_password', true), '');
BEGIN
    IF svc_password = '' THEN
        RAISE EXCEPTION 'mk_dashboard.svc_password 必須設定';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = svc) THEN
        EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', svc);
    END IF;
    EXECUTE format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', svc, svc_password);
    EXECUTE format('ALTER ROLE %I SET statement_timeout = %L', svc, '15s');
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), svc);

    -- 之後新增的資料表與序列自動授權給應用程式帳號（schema_migrations 例外，見 migrate.sh）。
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', target, svc);
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', target, svc);
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT USAGE, SELECT ON SEQUENCES TO %I', target, svc);
END
$$;
