"""migration 0003：已經有資料的看板升級成多看板時，既有的列表與標籤都歸給第一個看板「開發紀錄」，
而且那個看板維持全公司可見；全新建立的看板預設只有管理部。"""

import psycopg2
import pytest

from tests.conftest import SYSTEM_DIR, TEST_ROLE, admin_connect_kwargs

SCHEMA = "todo_boards_mig_test"


def render(name):
    return (SYSTEM_DIR / "migrations" / name).read_text(encoding="utf-8").replace("__SCHEMA__", SCHEMA).replace("__SVC_ROLE__", TEST_ROLE)


@pytest.fixture
def cur():
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    cursor = conn.cursor()
    cursor.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    cursor.execute(f"CREATE SCHEMA {SCHEMA}")
    yield cursor
    cursor.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    conn.close()


def test_existing_lists_and_labels_move_to_the_first_board(cur):
    cur.execute(render("0001_init.sql"))
    cur.execute(render("0002_import_progress_updates.sql"))
    # 升級前使用者已經建了一個列表與兩個標籤（部署在 VM 上的情況）
    cur.execute(f"INSERT INTO {SCHEMA}.lists (title, position) VALUES ('週會', 4)")
    cur.execute(f"INSERT INTO {SCHEMA}.labels (name, color) VALUES ('緊急', 'red'), ('業務部', 'blue')")
    cur.execute(f"SELECT count(*) FROM {SCHEMA}.lists")
    lists_before = cur.fetchone()[0]

    cur.execute(render("0003_boards.sql"))

    cur.execute(f"SELECT id, title, position, visibility FROM {SCHEMA}.boards")
    assert cur.fetchall() == [(1, "開發紀錄", 0, "all")]
    cur.execute(f"SELECT count(*), count(DISTINCT board_id), min(board_id) FROM {SCHEMA}.lists")
    assert cur.fetchone() == (lists_before, 1, 1), "所有既有列表（含系統列表）都在第一個看板"
    cur.execute(f"SELECT name, board_id FROM {SCHEMA}.labels ORDER BY name")
    assert cur.fetchall() == [("業務部", 1), ("緊急", 1)]
    cur.execute(f"SELECT board_id FROM {SCHEMA}.lists WHERE system_key = 'request-portal'")
    assert cur.fetchone() == (1,)


def test_new_boards_default_to_admin_only_and_names_are_unique_per_board(cur):
    cur.execute(render("0001_init.sql"))
    cur.execute(render("0002_import_progress_updates.sql"))
    cur.execute(render("0003_boards.sql"))
    cur.execute(f"INSERT INTO {SCHEMA}.boards (title, position) VALUES ('開會', 1) RETURNING visibility")
    assert cur.fetchone() == ("admin",)
    cur.execute(f"INSERT INTO {SCHEMA}.labels (board_id, name, color) VALUES (1, '緊急', 'red'), (2, '緊急', 'blue')")
    with pytest.raises(psycopg2.errors.UniqueViolation):
        cur.execute(f"INSERT INTO {SCHEMA}.labels (board_id, name, color) VALUES (2, ' 緊急 ', 'green')")
    with pytest.raises(psycopg2.errors.CheckViolation):
        cur.execute(f"INSERT INTO {SCHEMA}.boards (title, position, visibility) VALUES ('x', 2, 'everyone')")
    with pytest.raises(psycopg2.errors.ForeignKeyViolation):
        cur.execute(f"DELETE FROM {SCHEMA}.boards WHERE id = 1")  # 看板裡還有列表時不能直接刪
