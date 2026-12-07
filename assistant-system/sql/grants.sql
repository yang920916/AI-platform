-- 每次 migration 後重套一次，讓不帶權限的備份還原後也能恢復最小權限。
DO $$
DECLARE
    svc    text := coalesce(nullif(current_setting('assistant.svc_role', true), ''), 'assistant_svc');
    target text := coalesce(nullif(current_setting('assistant.schema', true), ''), 'assistant');
BEGIN
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', target, svc);
    EXECUTE format('GRANT USAGE ON TYPE %I.message_role TO %I', target, svc);
    EXECUTE format('GRANT USAGE ON TYPE %I.answer_state TO %I', target, svc);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO %I', target, svc);
    EXECUTE format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO %I', target, svc);
    IF to_regclass(format('%I.schema_migrations', target)) IS NOT NULL THEN
        EXECUTE format('REVOKE ALL ON %I.schema_migrations FROM %I', target, svc);
    END IF;
    -- 稽核只能新增與讀取；應用程式自己不能修改或刪除歷史。
    IF to_regclass(format('%I.query_audit', target)) IS NOT NULL THEN
        EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON %I.query_audit FROM %I', target, svc);
    END IF;
END
$$;
