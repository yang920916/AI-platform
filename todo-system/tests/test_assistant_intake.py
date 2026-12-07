"""工具間助理代送（助理 V2-S1）：員工在助理確認送出的問題，在「開發紀錄」看板的「助理代送」列表建一張卡片。
真的資料庫、真的路由；列表由真正的 migration 0015（建）與 0016（搬進開發紀錄看板）的內容建出（測試每次會清空資料表，所以這裡用同一份 SQL 重建）。"""

import threading

import psycopg2
import pytest
from fastapi.testclient import TestClient

from backend.config import config
from backend.main import app
from tests.conftest import SYSTEM_DIR, TEST_ROLE, TEST_SCHEMA, admin_connect_kwargs

KEY = "assistant-intake-key-0123456789"
SUBMISSION = "5b0c8d1e-aaaa-4bbb-8ccc-0123456789ab"
BOARD_TITLE = "開發紀錄"   # 助理代送是這個看板裡的一個列表（使用者更正：不是獨立的看板）
LIST_TITLE = "助理代送"


@pytest.fixture(autouse=True)
def intake_key(monkeypatch):
    monkeypatch.setattr(config, "assistant_intake_key", KEY)


def replay_0015(cur):
    sql = (SYSTEM_DIR / "migrations" / "0015_assistant_board.sql").read_text(encoding="utf-8").replace("__SCHEMA__", TEST_SCHEMA)
    cur.execute(sql[sql.index("DO $$"):sql.index("COMMENT ON TABLE")])


def replay_0016(cur):
    cur.execute((SYSTEM_DIR / "migrations" / "0016_assistant_list_in_board.sql").read_text(encoding="utf-8").replace("__SCHEMA__", TEST_SCHEMA))


@pytest.fixture
def assistant_board(admin_db):
    """清空後重建 migration 0015 建的看板與列表、再用 0016 搬進「開發紀錄」（只重播那兩個 DO 區塊，不重建資料表）；回傳「開發紀錄」看板的編號。"""
    cur = admin_db.cursor()
    replay_0015(cur)
    replay_0016(cur)
    cur.execute(f"SELECT id FROM {TEST_SCHEMA}.boards WHERE title = %s", (BOARD_TITLE,))
    return cur.fetchone()[0]


def client() -> TestClient:
    return TestClient(app)


def body(**over):
    data = {"submission_id": SUBMISSION, "user": {"username": "amy", "name": "王小美", "department": "業務部"},
            "question": "出差報帳金額超過一萬元要怎麼辦？", "note": "客戶 A 在問", "result": "知識庫查不到"}
    data.update(over)
    return data


def post(payload, key=KEY, **kwargs):
    headers = {"X-Internal-Api-Key": key} if key is not None else {}
    return client().post("/internal/assistant/submissions", json=payload, headers=headers, **kwargs)


def rows(admin_db, sql, *args):
    cur = admin_db.cursor()
    cur.execute(sql.replace("{s}", TEST_SCHEMA), args)
    return cur.fetchall()


# ── 看板本身（migration 0015）────────────────────────────────────────────

OLD_BOARD_TITLE = "助理代送"   # migration 0015 當時建的獨立看板名稱（0016 之後已經收進「開發紀錄」的列表）


def test_migration_0015_by_itself_created_the_private_board_with_three_lists_and_a_protected_first_list():
    schema = "todo_assistant_mig_test"
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    cur.execute(f"CREATE SCHEMA {schema}")
    try:
        for migration in sorted((SYSTEM_DIR / "migrations").glob("*.sql")):
            cur.execute(migration.read_text(encoding="utf-8").replace("__SCHEMA__", schema).replace("__SVC_ROLE__", TEST_ROLE))
            if migration.name.startswith("0015"):
                break
        cur.execute(f"SELECT id, title, position, visibility FROM {schema}.boards ORDER BY position")
        boards = cur.fetchall()
        assert [b[1] for b in boards] == ["開發紀錄", OLD_BOARD_TITLE] and [b[2] for b in boards] == [0, 1]
        assert boards[1][3] == "admin", "員工的問題預設只有管理部看得到"
        cur.execute(f"SELECT title, position, system_key FROM {schema}.lists WHERE board_id = %s ORDER BY position", (boards[1][0],))
        assert cur.fetchall() == [("待處理", 0, "assistant-intake"), ("處理中", 1, None), ("已處理", 2, None)]
        cur.execute(f"SELECT count(*) FROM {schema}.cards")
        assert cur.fetchone()[0] == 0
        # 再套一次（例如手動重跑）不會多出第二個看板
        cur.execute(next(m for m in sorted((SYSTEM_DIR / "migrations").glob("0015*"))).read_text(encoding="utf-8")
                    .replace("__SCHEMA__", schema).replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS", 1))
        cur.execute(f"SELECT count(*) FROM {schema}.boards WHERE title = %s", (OLD_BOARD_TITLE,))
        assert cur.fetchone()[0] == 1
    finally:
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.close()


def migrate_up_to_0015(cur, schema):
    for migration in sorted((SYSTEM_DIR / "migrations").glob("*.sql")):
        cur.execute(migration.read_text(encoding="utf-8").replace("__SCHEMA__", schema).replace("__SVC_ROLE__", TEST_ROLE))
        if migration.name.startswith("0015"):
            return


def apply_0016(cur, schema):
    cur.execute((SYSTEM_DIR / "migrations" / "0016_assistant_list_in_board.sql").read_text(encoding="utf-8").replace("__SCHEMA__", schema))


def test_migration_0016_folds_the_separate_board_into_a_list_without_losing_a_single_card():
    """已經套了 0015 的環境（使用者那邊已經有獨立看板，裡面可能已經有卡片）：0016 把系統列表搬進「開發紀錄」、改名「助理代送」，
    另外兩個列表裡的卡片一起搬進來（依原本的順序排在後面），空了的獨立看板刪掉；重跑不會出事。"""
    schema = "todo_assistant_0016_test"
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    cur.execute(f"CREATE SCHEMA {schema}")
    try:
        migrate_up_to_0015(cur, schema)
        cur.execute(f"SELECT id, title FROM {schema}.lists WHERE board_id = (SELECT id FROM {schema}.boards WHERE title = '助理代送') ORDER BY position")
        old = dict((title, list_id) for list_id, title in cur.fetchall())
        for list_title, position, card_title in [("待處理", 0, "第一題"), ("處理中", 0, "第二題"), ("處理中", 1, "第三題"), ("已處理", 0, "第四題")]:
            cur.execute(f"INSERT INTO {schema}.cards (list_id, position, title, created_by) VALUES (%s, %s, %s, 'system')", (old[list_title], position, card_title))
        cur.execute(f"SELECT revision FROM {schema}.board_state")
        revision = cur.fetchone()[0]

        apply_0016(cur, schema)

        cur.execute(f"SELECT title FROM {schema}.boards")
        assert [row[0] for row in cur.fetchall()] == ["開發紀錄"], "不再有獨立的「助理代送」看板"
        cur.execute(f"SELECT title, position, system_key FROM {schema}.lists ORDER BY position")
        assert cur.fetchall() == [("維護", 0, None), ("開發", 1, None), ("研究", 2, None), ("需求提報系統", 3, "request-portal"), ("助理代送", 4, "assistant-intake")]
        cur.execute(f"SELECT c.title, c.position FROM {schema}.cards c JOIN {schema}.lists l ON l.id = c.list_id WHERE l.title = '助理代送' ORDER BY c.position")
        assert cur.fetchall() == [("第一題", 0), ("第二題", 1), ("第三題", 2), ("第四題", 3)], "四張卡片都在，順序是原本的列表順序、卡片順序"
        cur.execute(f"SELECT count(*) FROM {schema}.cards")
        assert cur.fetchone()[0] == 4
        cur.execute(f"SELECT revision FROM {schema}.board_state")
        assert cur.fetchone()[0] == revision + 1, "修訂號加一，已經打開的畫面才會重新載入"

        apply_0016(cur, schema)  # 重跑：沒有東西可處理，不出錯、不動資料
        cur.execute(f"SELECT count(*) FROM {schema}.boards")
        assert cur.fetchone()[0] == 1
        cur.execute(f"SELECT count(*) FROM {schema}.lists WHERE system_key = 'assistant-intake'")
        assert cur.fetchone()[0] == 1
    finally:
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.close()


def test_migration_0016_leaves_alone_a_list_the_admin_team_already_arranged():
    """獨立看板不是系統建的（管理部自己動過）：不替他們做決定，什麼都不搬。"""
    schema = "todo_assistant_0016_hands_off"
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    cur.execute(f"CREATE SCHEMA {schema}")
    try:
        migrate_up_to_0015(cur, schema)
        cur.execute(f"UPDATE {schema}.boards SET created_by = 'boss' WHERE title = '助理代送'")
        apply_0016(cur, schema)
        cur.execute(f"SELECT title FROM {schema}.boards ORDER BY position")
        assert [row[0] for row in cur.fetchall()] == ["開發紀錄", "助理代送"]
        cur.execute(f"SELECT count(*) FROM {schema}.lists")
        assert cur.fetchone()[0] == 4 + 3
    finally:
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.close()


def test_a_fresh_install_ends_with_the_list_in_the_first_board():
    schema = "todo_assistant_0016_fresh"
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    cur.execute(f"CREATE SCHEMA {schema}")
    try:
        for migration in sorted((SYSTEM_DIR / "migrations").glob("*.sql")):
            cur.execute(migration.read_text(encoding="utf-8").replace("__SCHEMA__", schema).replace("__SVC_ROLE__", TEST_ROLE))
        cur.execute(f"SELECT b.title, l.title, l.system_key FROM {schema}.lists l JOIN {schema}.boards b ON b.id = l.board_id WHERE l.system_key = 'assistant-intake'")
        assert cur.fetchall() == [("開發紀錄", "助理代送", "assistant-intake")]
        cur.execute(f"SELECT count(*) FROM {schema}.boards")
        assert cur.fetchone()[0] == 1
    finally:
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        conn.close()


def test_the_assistant_list_is_a_system_list_inside_the_dev_log_board_not_a_board_of_its_own(assistant_board, admin_db, boss):
    assert [row[0] for row in rows(admin_db, "SELECT title FROM {s}.boards")] == [BOARD_TITLE], "只有「開發紀錄」一個看板：沒有另外一個叫「助理代送」的看板"
    board = boss.get("/api/board", params={"boardId": assistant_board}).json()
    assert [item["title"] for item in board["lists"]] == ["維護", "開發", "研究", "需求提報系統", LIST_TITLE], "「助理代送」是這個看板裡的列表，放在最後面"
    assert rows(admin_db, "SELECT system_key FROM {s}.lists WHERE title = %s", LIST_TITLE) == [("assistant-intake",)]
    first_list = next(item["id"] for item in board["lists"] if item["title"] == LIST_TITLE)
    response = boss.delete(f"/api/lists/{first_list}")
    assert response.status_code == 409 and "助理代送" in response.json()["detail"], "系統列表不能刪"
    assert boss.delete(f"/api/boards/{assistant_board}").status_code == 409, "看板有系統列表，不能整個刪掉"
    assert boss.patch(f"/api/lists/{first_list}", json={"title": "新來的"}).status_code == 200, "但可以改名"


# ── 金鑰 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key", [None, "", "wrong-key-wrong-key-123456", KEY + "x"])
def test_a_missing_or_wrong_key_is_refused_and_nothing_is_written(assistant_board, admin_db, key):
    assert post(body(), key=key).status_code == 401
    assert rows(admin_db, "SELECT count(*) FROM {s}.cards")[0][0] == 0 and rows(admin_db, "SELECT count(*) FROM {s}.assistant_intake")[0][0] == 0


@pytest.mark.parametrize("configured", ["", "short", "replace-with-a-long-random-value"])
def test_without_a_usable_key_configured_everything_is_refused(assistant_board, monkeypatch, configured):
    from backend.config import usable_key
    monkeypatch.setattr(config, "assistant_intake_key", usable_key(configured))
    assert post(body(), key=configured or "anything-anything-12345").status_code == 401
    assert client().get("/internal/assistant/status", headers={"X-Internal-Api-Key": configured or "x" * 20}).status_code == 401


def test_the_status_route_tells_whether_the_board_is_there(assistant_board):
    ok = client().get("/internal/assistant/status", headers={"X-Internal-Api-Key": KEY}).json()
    assert ok["ok"] is True and ok["boardTitle"] == BOARD_TITLE and ok["boardId"] == assistant_board and ok["listTitle"] == LIST_TITLE
    assert client().get("/internal/assistant/status").status_code == 401


def test_a_missing_list_is_reported_clearly_and_nothing_is_created(admin_db):
    status = client().get("/internal/assistant/status", headers={"X-Internal-Api-Key": KEY}).json()
    assert status["ok"] is False and "migration" in status["reason"]
    response = post(body())
    assert response.status_code == 503 and "助理代送" in response.json()["detail"]
    assert rows(admin_db, "SELECT count(*) FROM {s}.assistant_intake")[0][0] == 0, "沒建成卡片就不能留下紀錄，之後補送才建得出來"


# ── 建卡片 ──────────────────────────────────────────────────────────────

def test_a_submission_becomes_one_card_in_the_assistant_list_with_everything_the_employee_confirmed(assistant_board, admin_db, boss):
    response = post(body())
    assert response.status_code == 201
    result = response.json()
    assert result["created"] is True and result["boardId"] == assistant_board and result["boardTitle"] == BOARD_TITLE and result["cardId"]
    card = rows(admin_db, "SELECT c.title, c.description, c.created_by, l.title, l.board_id, c.source FROM {s}.cards c JOIN {s}.lists l ON l.id = c.list_id WHERE c.id = %s", result["cardId"])[0]
    title, description, created_by, list_title, board_id, source = card
    assert title == "【助理代送】出差報帳金額超過一萬元要怎麼辦？" and list_title == LIST_TITLE and board_id == assistant_board
    assert created_by == "system" and source == "manual"
    for expected in ("**提交人**：王小美（amy）", "**部門**：業務部", "**送出時間**：", "**助理查詢結果**：知識庫查不到",
                     "出差報帳金額超過一萬元要怎麼辦？", "客戶 A 在問"):
        assert expected in description, expected
    shown = boss.get(f"/api/cards/{result['cardId']}").json()
    assert shown["title"] == title
    assert rows(admin_db, "SELECT card_id FROM {s}.assistant_intake WHERE submission_id = %s", SUBMISSION) == [(result["cardId"],)]


def test_the_history_names_the_assistant_as_the_actor(assistant_board, admin_db):
    post(body())
    event = rows(admin_db, "SELECT actor_username, actor_name, source, action, board_title, list_title, summary FROM {s}.history_events WHERE action = 'card_created'")[0]
    assert event[:4] == ("system", "工具間助理（代送）", "system", "card_created") and event[4:6] == (BOARD_TITLE, LIST_TITLE)
    assert "王小美" in event[6]


def test_a_note_is_optional_and_a_department_is_optional(assistant_board, admin_db):
    result = post(body(note="", user={"username": "amy"})).json()
    description = rows(admin_db, "SELECT description FROM {s}.cards WHERE id = %s", result["cardId"])[0][0]
    assert "（沒有補充）" in description and "**部門**" not in description and "**提交人**：amy（amy）" in description


def test_a_long_multiline_question_gets_a_short_one_line_title_and_stays_whole_in_the_body(assistant_board, admin_db):
    question = "第一行很長" * 20 + "\n第二行\n\n第三行"
    result = post(body(question=question)).json()
    title, description = rows(admin_db, "SELECT title, description FROM {s}.cards WHERE id = %s", result["cardId"])[0]
    assert title.startswith("【助理代送】") and title.endswith("…") and "\n" not in title and len(title) <= 60
    assert question in description


def test_new_cards_are_appended_in_order(assistant_board, admin_db):
    for index in range(3):
        post(body(submission_id=f"submission-number-{index}", question=f"第 {index} 題"))
    assert [r[0] for r in rows(admin_db, "SELECT title FROM {s}.cards ORDER BY position")] == [f"【助理代送】第 {i} 題" for i in range(3)]


# ── 不重複 ──────────────────────────────────────────────────────────────

def test_the_same_submission_arriving_twice_makes_one_card(assistant_board, admin_db):
    first, second = post(body()), post(body(note="換了補充也一樣"))
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["created"] is False and second.json()["cardId"] == first.json()["cardId"]
    assert rows(admin_db, "SELECT count(*) FROM {s}.cards")[0][0] == 1
    assert "換了補充" not in rows(admin_db, "SELECT description FROM {s}.cards")[0][0], "重送不會改掉已經建好的卡片"


def test_two_requests_at_the_same_moment_still_make_one_card(assistant_board, admin_db):
    codes = []

    def send():
        codes.append(post(body()).status_code)

    threads = [threading.Thread(target=send) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [200, 200, 200, 201]
    assert rows(admin_db, "SELECT count(*) FROM {s}.cards")[0][0] == 1


def test_a_card_the_admin_team_deleted_does_not_grow_back_on_a_retry(assistant_board, admin_db, boss):
    card = post(body()).json()["cardId"]
    assert boss.delete(f"/api/cards/{card}").status_code == 200
    again = post(body())
    assert again.status_code == 200 and again.json()["created"] is False and again.json()["cardId"] is None
    assert rows(admin_db, "SELECT count(*) FROM {s}.cards")[0][0] == 0


# ── 檢查 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("payload", [
    body(submission_id="short"), body(submission_id="has spaces in it!!"), body(submission_id=None), body(submission_id=12345678),
    body(user=None), body(user="amy"), body(user={"name": "沒有帳號"}), body(user={"username": ""}),
    body(question=""), body(question="   "), body(question=None), body(question=123), body(question="問" * 2001),
    body(note="註" * 1001), body(note=["a"]), body(result="果" * 201), body(user={"username": "a" * 101}),
])
def test_bad_content_is_refused_and_nothing_is_written(assistant_board, admin_db, payload):
    response = post(payload)
    assert response.status_code == 422 and response.json()["detail"]
    assert rows(admin_db, "SELECT count(*) FROM {s}.cards")[0][0] == 0 and rows(admin_db, "SELECT count(*) FROM {s}.assistant_intake")[0][0] == 0


def test_not_json_and_not_an_object_are_refused(assistant_board):
    assert client().post("/internal/assistant/submissions", content=b"not json", headers={"X-Internal-Api-Key": KEY}).status_code == 400
    assert post(["a", "b"]).status_code == 400
    assert post("text").status_code == 400


def test_the_limits_are_accepted_exactly(assistant_board):
    assert post(body(question="問" * 2000, note="註" * 1000, result="果" * 200, user={"username": "a" * 100, "name": "名" * 100})).status_code == 201


def test_text_that_looks_like_markup_is_stored_as_plain_text(assistant_board, admin_db):
    question = "<script>alert(1)</script> [點我](javascript:alert(1)) \x00 隱藏"
    result = post(body(question=question)).json()
    description = rows(admin_db, "SELECT description FROM {s}.cards WHERE id = %s", result["cardId"])[0][0]
    assert "<script>alert(1)</script>" in description and "\x00" not in description, "原樣存成文字（畫面用安全的 Markdown 轉成節點，不執行），控制字元拿掉"


def test_the_route_is_not_reachable_with_a_login_session_only(assistant_board, boss):
    assert boss.post("/internal/assistant/submissions", json=body()).status_code == 401, "管理員登入也不能直接呼叫：只認助理的金鑰"


def test_batch_status_distinguishes_a_deleted_card_from_an_unrecognized_id(assistant_board, boss):
    alive_id = "working-card"
    deleted = post(body()).json()["cardId"]
    assert post(body(submission_id=alive_id)).status_code == 201
    assert boss.delete(f"/api/cards/{deleted}").status_code == 200

    url = "/internal/assistant/submissions/status"
    payload = {"submission_ids": [SUBMISSION, alive_id, "never-seen"]}
    assert boss.post(url, json=payload).status_code == 401
    headers = {"X-Internal-Api-Key": KEY}
    response = client().post(url, json=payload, headers=headers)
    assert response.status_code == 200
    assert response.json() == {"statuses": {SUBMISSION: "deleted", alive_id: "present"}}
    for invalid in (["x"], [alive_id] * 201, [None], "x"):
        assert client().post(url, json={"submission_ids": invalid}, headers=headers).status_code == 422


def test_a_suggested_department_is_written_in_the_card_but_never_touches_the_labels(assistant_board, admin_db, boss):
    """使用者要求：不要自己動標籤。建議的部門只寫在卡片內文，不建立標籤、不貼標籤、不改既有標籤。"""
    made = boss.post("/api/labels", json={"boardId": assistant_board, "name": "進行中", "color": "blue"})
    assert made.status_code == 201, made.text
    labels_before = rows(admin_db, "SELECT id, name, color, board_id FROM {s}.labels ORDER BY id")
    assert len(labels_before) == 1

    department = {"id": "11111111-2222-3333-4444-555555555555", "name": "人資部", "path": "管理部 › 人資部"}
    received = post(body(suggested_department=department)).json()
    detail = boss.get(f"/api/cards/{received['cardId']}").json()
    assert received["suggestedDepartment"] == department["path"]
    assert "建議詢問的部門**：管理部 › 人資部" in detail["description"]
    assert rows(admin_db, "SELECT label_id FROM {s}.card_labels WHERE card_id = %s", received["cardId"]) == []

    long_name = "人" * 35
    second = post(body(submission_id="another-one", suggested_department={**department, "name": long_name, "path": f"管理部 › {long_name}"}))
    assert second.status_code == 201
    assert f"管理部 › {long_name}" in boss.get(f"/api/cards/{second.json()['cardId']}").json()["description"]

    retry = post(body(suggested_department={**department, "path": "別的路徑"})).json()
    assert retry["created"] is False and retry["suggestedDepartment"] == department["path"]
    plain = post(body(submission_id="plain-submission")).json()
    assert "建議詢問的部門" not in boss.get(f"/api/cards/{plain['cardId']}").json()["description"]

    assert rows(admin_db, "SELECT id, name, color, board_id FROM {s}.labels ORDER BY id") == labels_before, "看板的標籤沒有多、沒有少、沒有被改"
    assert rows(admin_db, "SELECT count(*) FROM {s}.card_labels") == [(0,)], "沒有任何卡片被貼標籤"
    assert rows(admin_db, "SELECT count(*) FROM {s}.history_events WHERE entity = 'label' AND source = 'system'") == [(0,)], "歷史裡沒有系統動過標籤的紀錄"
