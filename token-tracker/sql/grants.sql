-- 應用程式帳號對 token_tracker schema 的權限，每次執行 migrate.sh 都會重新套用（可重複執行）。
--
-- 為什麼不只靠 bootstrap_roles.sql 的預設權限：預設權限只對「之後新建」的資料表生效。平台的備份用
-- pg_dump --no-owner --no-privileges，備份還原回來的資料表沒有任何授權，應用程式帳號會整個讀不到
-- （備份還原演練實際遇到過）。這裡把需要的權限全部明確再給一次，還原之後下一次 docker compose up 就修好。
--
-- 傳入（與 bootstrap_roles.sql 同名）：token_tracker.svc_role、token_tracker.schema。

DO $$
DECLARE
    svc    text := coalesce(nullif(current_setting('token_tracker.svc_role', true), ''), 'token_tracker_svc');
    target text := coalesce(nullif(current_setting('token_tracker.schema', true), ''), 'token_tracker');
BEGIN
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', target, svc);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO %I', target, svc);
    EXECUTE format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO %I', target, svc);

    -- 追蹤 migration 的表只有 migrate.sh（app_admin）能碰。
    IF to_regclass(format('%I.schema_migrations', target)) IS NOT NULL THEN
        EXECUTE format('REVOKE ALL ON %I.schema_migrations FROM %I', target, svc);
    END IF;
    -- 稽核紀錄只能新增與讀取：應用程式帳號自己也改不了、刪不掉。
    IF to_regclass(format('%I.audit_log', target)) IS NOT NULL THEN
        EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON %I.audit_log FROM %I', target, svc);
    END IF;
    -- 超過一年的稽核紀錄只能由這個固定的函式清除。
    IF to_regprocedure(format('%I.purge_old_audit()', target)) IS NOT NULL THEN
        EXECUTE format('GRANT EXECUTE ON FUNCTION %I.purge_old_audit() TO %I', target, svc);
    END IF;
END
$$;
