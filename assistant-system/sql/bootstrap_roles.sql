-- 工具間助理的專用資料庫帳號；每次 migrate.sh 都會重跑，輪替密碼不需要 migration。
DO $$
DECLARE
    svc          text := coalesce(nullif(current_setting('assistant.svc_role', true), ''), 'assistant_svc');
    target       text := coalesce(nullif(current_setting('assistant.schema', true), ''), 'assistant');
    svc_password text := coalesce(current_setting('assistant.svc_password', true), '');
BEGIN
    IF svc_password = '' THEN
        RAISE EXCEPTION 'assistant.svc_password 必須設定';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = svc) THEN
        EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', svc);
    END IF;
    EXECUTE format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', svc, svc_password);
    EXECUTE format('ALTER ROLE %I SET statement_timeout = %L', svc, '15s');
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), svc);
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', target, svc);
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', target, svc);
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT USAGE, SELECT ON SEQUENCES TO %I', target, svc);
END
$$;
