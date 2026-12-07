"""migration：結構與限制，以及把舊「施工進度」搬進看板。"""

import psycopg2
import pytest

from tests.conftest import SYSTEM_DIR, TEST_ROLE, admin_connect_kwargs

IMPORT_SCHEMA = "todo_import_test"


def test_constraints_in_the_schema(admin_db):
    cur = admin_db.cursor()
    cur.execute("SELECT id FROM todo_test.lists WHERE title = '維護'")
    list_id = cur.fetchone()[0]
    bad = [
        ("INSERT INTO todo_test.labels (name, color) VALUES ('x', 'magenta')", "標籤只允許固定的幾種顏色"),
        (f"INSERT INTO todo_test.cards (list_id, position, title, source) VALUES ({list_id}, 0, 't', 'request')", "自動卡片一定要有來源編號"),
        (f"INSERT INTO todo_test.cards (list_id, position, title, source, source_ref) VALUES ({list_id}, 0, 't', 'manual', 'REQ-1')", "手動卡片不能有來源編號"),
        (f"INSERT INTO todo_test.cards (list_id, position, title) VALUES ({list_id}, 0, '   ')", "標題不能空白"),
        ("INSERT INTO todo_test.board_state (singleton) VALUES (false)", "看板修訂號只有一列"),
    ]
    for statement, reason in bad:
        try:
            cur.execute(statement)
        except psycopg2.Error:
            continue
        pytest.fail(f"應該被資料庫擋下：{reason}")
    # 同一個需求只會有一張卡片
    ref = "INSERT INTO todo_test.cards (list_id, position, title, source, source_ref) VALUES (%s, 0, 't', 'request', 'REQ-9')"
    cur.execute(ref, (list_id,))
    with pytest.raises(psycopg2.errors.UniqueViolation):
        cur.execute(ref, (list_id,))
    cur.execute("INSERT INTO todo_test.cards (list_id, position, title) VALUES (%s, 0, '卡')", (list_id,))
    with pytest.raises(psycopg2.errors.ForeignKeyViolation):
        cur.execute("DELETE FROM todo_test.lists WHERE id = %s", (list_id,))


@pytest.fixture
def import_schema():
    """獨立的 schema 與一份假的舊「施工進度」資料表（iam.progress_updates）；用完全部清掉。"""
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT to_regclass('iam.progress_updates')")
    if cur.fetchone()[0] is not None:
        conn.close()
        pytest.skip("這個資料庫有真正的 iam.progress_updates，不在這裡建假資料")
    cur.execute("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'iam')")
    iam_existed = cur.fetchone()[0]
    cur.execute("CREATE SCHEMA IF NOT EXISTS iam")
    cur.execute(
        "CREATE TABLE iam.progress_updates (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), system_name text NOT NULL, detail text NOT NULL, "
        "created_at bigint NOT NULL, updated_at bigint NOT NULL, status text NOT NULL DEFAULT 'maintaining')"
    )
    cur.execute(f"DROP SCHEMA IF EXISTS {IMPORT_SCHEMA} CASCADE")
    cur.execute(f"CREATE SCHEMA {IMPORT_SCHEMA}")
    yield cur
    cur.execute(f"DROP SCHEMA IF EXISTS {IMPORT_SCHEMA} CASCADE")
    cur.execute("DROP TABLE iam.progress_updates")
    if not iam_existed:
        cur.execute("DROP SCHEMA iam")
    conn.close()


def run_all_migrations(cur):
    for migration in sorted((SYSTEM_DIR / "migrations").glob("*.sql")):
        cur.execute(migration.read_text(encoding="utf-8").replace("__SCHEMA__", IMPORT_SCHEMA).replace("__SVC_ROLE__", TEST_ROLE))


def test_old_progress_updates_move_into_the_board(import_schema):
    cur = import_schema
    rows = [
        ("會議記錄", "修正逐字稿", 100, 400, "maintaining"),
        ("Meeting 系統", "整合 RAG", 100, 500, "maintaining"),
        ("AI 工具間", "做 Dashboard", 100, 300, "developing"),
        ("PII", "上線完成", 100, 200, "done"),
        ("   ", "沒有名稱的不搬", 100, 100, "maintaining"),
    ]
    cur.executemany(
        "INSERT INTO iam.progress_updates (system_name, detail, created_at, updated_at, status) VALUES (%s, %s, %s, %s, %s)", rows
    )
    run_all_migrations(cur)
    cur.execute(
        f"SELECT l.title, c.position, c.title, c.description, c.created_by, "
        f"COALESCE((SELECT string_agg(lb.name, ',') FROM {IMPORT_SCHEMA}.card_labels cl JOIN {IMPORT_SCHEMA}.labels lb ON lb.id = cl.label_id WHERE cl.card_id = c.id), '') "
        f"FROM {IMPORT_SCHEMA}.cards c JOIN {IMPORT_SCHEMA}.lists l ON l.id = c.list_id ORDER BY l.position, c.position"
    )
    assert cur.fetchall() == [
        ("維護", 0, "Meeting 系統", "整合 RAG", "施工進度匯入", ""),     # 最近更新的排前面
        ("維護", 1, "會議記錄", "修正逐字稿", "施工進度匯入", ""),
        ("維護", 2, "PII", "上線完成", "施工進度匯入", "已完成"),  # 已完成：同一列表加「已完成」標籤
        ("開發", 0, "AI 工具間", "做 Dashboard", "施工進度匯入", ""),
    ]
    cur.execute("SELECT count(*) FROM iam.progress_updates")
    assert cur.fetchone()[0] == 5, "舊資料表原封不動"


def test_import_skips_quietly_when_there_is_no_old_table():
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT to_regclass('iam.progress_updates')")
    if cur.fetchone()[0] is not None:
        conn.close()
        pytest.skip("這個資料庫有真正的 iam.progress_updates")
    cur.execute(f"DROP SCHEMA IF EXISTS {IMPORT_SCHEMA} CASCADE")
    cur.execute(f"CREATE SCHEMA {IMPORT_SCHEMA}")
    try:
        run_all_migrations(cur)
        cur.execute(f"SELECT count(*) FROM {IMPORT_SCHEMA}.cards")
        assert cur.fetchone()[0] == 0
        cur.execute(f"SELECT count(*) FROM {IMPORT_SCHEMA}.lists")
        assert cur.fetchone()[0] == 4 + 1, "開發紀錄的 4 個列表，加上 migration 0015 建、0016 搬進開發紀錄的「助理代送」列表（不再有獨立的看板）"
    finally:
        cur.execute(f"DROP SCHEMA IF EXISTS {IMPORT_SCHEMA} CASCADE")
        conn.close()
