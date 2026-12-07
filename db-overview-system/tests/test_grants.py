"""遮罩落實到資料庫權限：scripts/sync_masking_grants.py 背後的 backend/grants.py。"""

import psycopg2
import psycopg2.errors
import pytest

from backend import grants, visibility

from .conftest import VIEWER_PASSWORD, VIEWER_ROLE, admin_connect_kwargs


def _viewer_connection():
    kwargs = admin_connect_kwargs()
    kwargs.update(user=VIEWER_ROLE, password=VIEWER_PASSWORD)
    conn = psycopg2.connect(**kwargs)
    conn.autocommit = True
    return conn


def _sync(conn):
    return grants.sync(conn, VIEWER_ROLE, visibility.hidden_patterns_from_env())


def _check(conn):
    return grants.check(conn, VIEWER_ROLE, visibility.hidden_patterns_from_env())


def _can_select(sql: str) -> bool:
    conn = _viewer_connection()
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(sql)
                return True
            except psycopg2.errors.InsufficientPrivilege:
                return False
    finally:
        conn.close()


def test_sync_opens_only_the_non_sensitive_columns(fixture_schemas):
    summary = _sync(fixture_schemas)

    assert summary["masked"] > 0
    assert summary["open"] > 0
    assert _can_select("SELECT id, username FROM dbo_fixture_secret.accounts")
    assert not _can_select("SELECT password_hash FROM dbo_fixture_secret.accounts")
    assert not _can_select("SELECT * FROM dbo_fixture_secret.accounts")
    # 整張表都是敏感欄位：一個欄位都讀不到。
    assert not _can_select("SELECT password_hash FROM dbo_fixture_data.all_masked")
    assert not _can_select("SELECT api_secret FROM dbo_fixture_data.all_masked")
    # PK 是被遮罩的欄位時，表的其他欄位照常可讀。
    assert _can_select("SELECT username FROM dbo_fixture_data.sessions_like")
    assert not _can_select("SELECT token_hash FROM dbo_fixture_data.sessions_like")


def test_sync_is_idempotent_and_leaves_no_drift(fixture_schemas):
    first = _sync(fixture_schemas)
    second = _sync(fixture_schemas)

    assert first == second
    assert _check(fixture_schemas) == {"leaks": [], "pending": []}


def test_new_columns_are_unreadable_until_the_next_sync(fixture_schemas):
    # 預設拒絕：新欄位忘了同步，只會讀不到，不會多露出資料。
    with fixture_schemas.cursor() as cur:
        cur.execute("ALTER TABLE dbo_fixture_data.no_pk ADD COLUMN extra text")
    try:
        assert not _can_select("SELECT extra FROM dbo_fixture_data.no_pk")
        pending = {(i["schema"], i["table"], i["column"]) for i in _check(fixture_schemas)["pending"]}
        assert ("dbo_fixture_data", "no_pk", "extra") in pending

        _sync(fixture_schemas)
        assert _can_select("SELECT extra FROM dbo_fixture_data.no_pk")
    finally:
        with fixture_schemas.cursor() as cur:
            cur.execute("ALTER TABLE dbo_fixture_data.no_pk DROP COLUMN IF EXISTS extra")


def test_new_sensitive_looking_columns_stay_masked_after_sync(fixture_schemas):
    with fixture_schemas.cursor() as cur:
        cur.execute("ALTER TABLE dbo_fixture_data.no_pk ADD COLUMN reset_token text")
    try:
        _sync(fixture_schemas)
        assert not _can_select("SELECT reset_token FROM dbo_fixture_data.no_pk")
        assert _can_select("SELECT a, b FROM dbo_fixture_data.no_pk")
    finally:
        with fixture_schemas.cursor() as cur:
            cur.execute("ALTER TABLE dbo_fixture_data.no_pk DROP COLUMN IF EXISTS reset_token")


def test_check_reports_a_leak_and_sync_closes_it(fixture_schemas):
    # 有人手動多授權了被遮罩的欄位。
    with fixture_schemas.cursor() as cur:
        cur.execute(f'GRANT SELECT (password_hash) ON dbo_fixture_secret.accounts TO "{VIEWER_ROLE}"')
    try:
        assert _can_select("SELECT password_hash FROM dbo_fixture_secret.accounts")
        leaks = {(i["schema"], i["table"], i["column"]) for i in _check(fixture_schemas)["leaks"]}
        assert ("dbo_fixture_secret", "accounts", "password_hash") in leaks
    finally:
        _sync(fixture_schemas)
    assert not _can_select("SELECT password_hash FROM dbo_fixture_secret.accounts")
    assert _check(fixture_schemas)["leaks"] == []


def test_sync_revokes_table_level_grants_that_would_bypass_masking(fixture_schemas):
    with fixture_schemas.cursor() as cur:
        cur.execute(f'GRANT SELECT ON dbo_fixture_secret.accounts TO "{VIEWER_ROLE}"')
    assert _can_select("SELECT password_hash FROM dbo_fixture_secret.accounts")

    _sync(fixture_schemas)

    assert not _can_select("SELECT password_hash FROM dbo_fixture_secret.accounts")


def test_hidden_schemas_get_no_access(fixture_schemas):
    _sync(fixture_schemas)
    assert not _can_select("SELECT id FROM dbo_fixture_hidden_test.scratch")


def test_rag_content_columns_are_not_readable_but_the_rest_of_the_table_is(fixture_schemas):
    with fixture_schemas.cursor() as cur:
        cur.execute("SELECT to_regclass('rag_system.documents') IS NOT NULL AND to_regclass('rag_system.chunks') IS NOT NULL")
        if not cur.fetchone()[0]:
            pytest.skip("這個資料庫還沒有套用 rag-system 的 migration")
    _sync(fixture_schemas)

    for table in ("documents", "chunks"):
        assert _can_select(f"SELECT id FROM rag_system.{table}")
        assert not _can_select(f"SELECT content FROM rag_system.{table}")
        assert not _can_select(f"SELECT * FROM rag_system.{table}")  # * 包含 content
        assert not _can_select(f"SELECT id FROM rag_system.{table} WHERE content LIKE 'x%'")
    assert _check(fixture_schemas)["leaks"] == []


def test_assistant_history_content_is_not_readable_but_statistics_are(fixture_schemas):
    with fixture_schemas.cursor() as cur:
        cur.execute(
            "SELECT to_regclass('assistant.conversations') IS NOT NULL "
            "AND to_regclass('assistant.messages') IS NOT NULL"
        )
        if not cur.fetchone()[0]:
            pytest.skip("這個資料庫還沒有套用 assistant-system 的 migration")
    _sync(fixture_schemas)

    assert not _can_select("SELECT title FROM assistant.conversations")
    assert not _can_select("SELECT content FROM assistant.messages")
    assert not _can_select("SELECT sources FROM assistant.messages")
    assert not _can_select("SELECT * FROM assistant.messages")
    assert _can_select("SELECT role, state, deep, created_at FROM assistant.messages")
    assert _can_select("SELECT collections_searched, state, deep, duration_ms FROM assistant.query_audit")
    assert _check(fixture_schemas)["leaks"] == []


def test_the_sync_script_runs_end_to_end(fixture_schemas):
    import subprocess
    import sys
    from pathlib import Path

    admin = admin_connect_kwargs()
    script = Path(__file__).resolve().parents[1] / "scripts" / "sync_masking_grants.py"
    env = {
        "PGHOST": admin["host"], "PGPORT": str(admin["port"]), "PGDATABASE": admin["dbname"],
        "PGUSER": admin["user"], "PGPASSWORD": admin["password"], "PATH": "/usr/bin:/bin",
    }
    done = subprocess.run([sys.executable, str(script), "--role", VIEWER_ROLE], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "已同步" in done.stdout

    checked = subprocess.run([sys.executable, str(script), "--role", VIEWER_ROLE, "--check"], env=env, capture_output=True, text=True)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "仍讀得到：0" in checked.stdout


def test_the_sync_script_skips_quietly_when_the_role_does_not_exist(fixture_schemas):
    # 資料庫總覽的 migration 被略過（.env 沒設密碼）時，唯讀帳號不存在：不能讓 compose up 因此失敗。
    import subprocess
    import sys
    from pathlib import Path

    admin = admin_connect_kwargs()
    script = Path(__file__).resolve().parents[1] / "scripts" / "sync_masking_grants.py"
    env = {
        "PGHOST": admin["host"], "PGPORT": str(admin["port"]), "PGDATABASE": admin["dbname"],
        "PGUSER": admin["user"], "PGPASSWORD": admin["password"], "PATH": "/usr/bin:/bin",
    }
    for extra in ([], ["--check"]):
        done = subprocess.run([sys.executable, str(script), "--role", "dbo_fixture_no_such_role", *extra],
                              env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        assert "不存在" in done.stdout and "略過" in done.stdout
