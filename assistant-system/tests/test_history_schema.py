import psycopg2
import pytest

from conftest import TEST_PASSWORD, TEST_ROLE, TEST_SCHEMA, admin_connect_kwargs


def _service_connection():
    kwargs = admin_connect_kwargs()
    return psycopg2.connect(
        host=kwargs["host"], port=kwargs["port"], dbname=kwargs["dbname"],
        user=TEST_ROLE, password=TEST_PASSWORD,
        options=f"-c search_path={TEST_SCHEMA},public",
    )


def test_real_migrations_create_private_history_tables(assistant_database):
    cur = assistant_database.cursor()
    cur.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema=%s ORDER BY table_name",
        (TEST_SCHEMA,),
    )
    assert {row[0] for row in cur.fetchall()} == {
        "answer_feedback", "button_bindings", "button_clicks", "buttons", "conversations", "messages", "query_audit", "schema_migrations",
        "settings", "submissions", "suggestion_clicks",
    }

    cur.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema=%s AND column_name ILIKE '%%reason%%'",
        (TEST_SCHEMA,),
    )
    assert cur.fetchall() == []


def test_audit_schema_has_no_question_or_answer_text_columns(assistant_database):
    cur = assistant_database.cursor()
    cur.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema=%s AND table_name='query_audit' ORDER BY ordinal_position",
        (TEST_SCHEMA,),
    )
    columns = dict(cur.fetchall())
    assert columns == {
        "id": "bigint", "user_id": "uuid", "conversation_id": "uuid",
        "occurred_at": "timestamp with time zone", "collections_searched": "integer",
        "state": "USER-DEFINED", "deep": "boolean", "duration_ms": "integer",
        # 管理頁統計用（0003）：只有時間與是否失敗，仍然沒有任何文字欄位。
        "first_token_ms": "integer", "queue_ms": "integer", "failed": "boolean",
    }


def test_audit_stays_append_only_including_the_new_columns_and_settings_has_a_whitelist(assistant_database):
    conn = _service_connection()
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO query_audit(user_id,state,first_token_ms,queue_ms,failed) VALUES (%s,'grounded',500,0,false)",
        ("11111111-1111-1111-1111-111111111111",),
    )
    for sql in ("UPDATE query_audit SET failed=true", "UPDATE query_audit SET first_token_ms=1", "DELETE FROM query_audit", "TRUNCATE query_audit"):
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            cur.execute(sql)
    # 設定只能是白名單裡的幾項：金鑰、網址這類不能被塞進管理頁的設定表
    with pytest.raises(psycopg2.errors.CheckViolation):
        cur.execute("INSERT INTO settings(key,value) VALUES ('llm_api_key', '\"x\"'::jsonb)")
    cur.execute("INSERT INTO settings(key,value) VALUES ('paused', 'true'::jsonb)")
    cur.execute("INSERT INTO settings(key,value) VALUES ('rag_min_score', '0.45'::jsonb)")  # 0004 加入的白名單項目
    conn.close()
    assistant_database.cursor().execute(f"DELETE FROM {TEST_SCHEMA}.settings; DELETE FROM {TEST_SCHEMA}.query_audit")


def test_service_role_can_read_and_write_feedback_through_the_real_grants(assistant_database):
    conn = _service_connection()
    conn.autocommit = True
    cur = conn.cursor()
    message_id, user_id = "00000000-0000-0000-0000-0000000000f1", "11111111-1111-1111-1111-111111111111"
    cur.execute("INSERT INTO answer_feedback(message_id,user_id,rating) VALUES (%s,%s,'helpful')", (message_id, user_id))
    cur.execute("UPDATE answer_feedback SET rating='not_helpful' WHERE message_id=%s", (message_id,))
    cur.execute("SELECT rating FROM answer_feedback WHERE message_id=%s", (message_id,))
    assert cur.fetchone()[0] == "not_helpful"
    cur.execute("DELETE FROM answer_feedback WHERE message_id=%s", (message_id,))
    try:
        cur.execute("INSERT INTO answer_feedback(message_id,user_id,rating) VALUES (%s,%s,'great')", (message_id, user_id))
        raise AssertionError("評價只能是 helpful／not_helpful")
    except psycopg2.errors.CheckViolation:
        pass
    conn.close()


def test_service_role_can_use_history_but_not_migration_tracking(assistant_database):
    conn = _service_connection()
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO conversations(id,user_id,title) VALUES (%s,%s,%s)",
        ("00000000-0000-0000-0000-000000000001", "11111111-1111-1111-1111-111111111111", "測試對話"),
    )
    cur.execute(
        "INSERT INTO messages(id,conversation_id,role,content) VALUES (%s,%s,'user',%s)",
        ("00000000-0000-0000-0000-000000000002", "00000000-0000-0000-0000-000000000001", "測試問題"),
    )
    cur.execute("SELECT content FROM messages WHERE id=%s", ("00000000-0000-0000-0000-000000000002",))
    assert cur.fetchone() == ("測試問題",)
    try:
        cur.execute("SELECT * FROM schema_migrations")
    except psycopg2.errors.InsufficientPrivilege:
        pass
    else:
        raise AssertionError("應用程式帳號不應讀取 migration 追蹤表")
    conn.close()
