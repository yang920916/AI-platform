"""列表與卡片：新增、改名、排序、搬移、刪除，以及修訂號（畫面靠它知道要不要重新載入）。"""

from tests.conftest import new_card, revision


def titles(board):
    return [item["title"] for item in board["lists"]]


def card_titles(board, list_title):
    return [card["title"] for card in next(item for item in board["lists"] if item["title"] == list_title)["cards"]]


def test_seeded_lists_are_the_four_requested_ones(boss):
    board = boss.get("/api/board").json()
    assert titles(board) == ["維護", "開發", "研究", "需求提報系統"]
    assert [item["systemKey"] for item in board["lists"]] == [None, None, None, "request-portal"]
    assert all(item["cards"] == [] for item in board["lists"])


def test_create_rename_and_reorder_lists(boss):
    board = boss.post("/api/lists", json={"boardId": 1, "title": "  待討論  "}).json()
    assert titles(board)[-1] == "待討論"
    new_id = board["lists"][-1]["id"]
    board = boss.patch(f"/api/lists/{new_id}", json={"title": "📦 待討論"}).json()
    assert titles(board)[-1] == "📦 待討論"
    board = boss.post(f"/api/lists/{new_id}/move", json={"index": 0}).json()
    assert titles(board) == ["📦 待討論", "維護", "開發", "研究", "需求提報系統"]
    board = boss.post(f"/api/lists/{new_id}/move", json={"index": 999}).json()
    assert titles(board)[-1] == "📦 待討論"


def test_list_title_must_not_be_blank_or_too_long(boss):
    assert boss.post("/api/lists", json={"boardId": 1, "title": "   "}).status_code == 422
    assert boss.post("/api/lists", json={"boardId": 1, "title": "x" * 61}).status_code == 422
    assert boss.post("/api/lists", json={"boardId": 1, "title": "ok", "extra": 1}).status_code == 422


def test_cannot_delete_system_list_or_list_with_cards(boss):
    board = boss.get("/api/board").json()
    system = next(item for item in board["lists"] if item["systemKey"])
    refused = boss.delete(f"/api/lists/{system['id']}")
    assert refused.status_code == 409 and "系統使用" in refused.json()["detail"]

    maintain = next(item for item in board["lists"] if item["title"] == "維護")
    new_card(boss, "有卡片", "維護")
    refused = boss.delete(f"/api/lists/{maintain['id']}")
    assert refused.status_code == 409 and "還有卡片" in refused.json()["detail"]


def test_delete_empty_list_renumbers_the_rest(boss, admin_db):
    board = boss.post("/api/lists", json={"boardId": 1, "title": "暫存"}).json()
    temp_id = board["lists"][-1]["id"]
    board = boss.post(f"/api/lists/{temp_id}/move", json={"index": 1}).json()
    board = boss.delete(f"/api/lists/{temp_id}").json()
    assert titles(board) == ["維護", "開發", "研究", "需求提報系統"]
    cur = admin_db.cursor()
    cur.execute("SELECT array_agg(position ORDER BY position) FROM todo_test.lists")
    assert cur.fetchone()[0] == [0, 1, 2, 3]


def test_create_card_appends_to_list_and_logs_activity(boss):
    first = new_card(boss, "會議記錄", "維護")
    second = new_card(boss, "Meeting 系統", "維護")
    assert card_titles(boss.get("/api/board").json(), "維護") == ["會議記錄", "Meeting 系統"]
    assert first["listTitle"] == "維護"
    assert first["activities"][0]["message"] == "將這張卡片新增到「維護」"
    assert first["activities"][0]["actorName"] == "管理部主管"
    assert second["id"] != first["id"]


def test_create_card_validation(boss):
    board = boss.get("/api/board").json()
    target = board["lists"][0]["id"]
    assert boss.post("/api/cards", json={"listId": target, "title": "  "}).status_code == 422
    assert boss.post("/api/cards", json={"listId": target, "title": "x" * 201}).status_code == 422
    assert boss.post("/api/cards", json={"listId": 999999, "title": "找不到列表"}).status_code == 404


def test_update_card_title_description_and_due_date(boss):
    card = new_card(boss, "舊標題", "開發")
    updated = boss.patch(f"/api/cards/{card['id']}", json={"title": "新標題", "description": "- 一\n  - 二", "dueDate": "2026-12-31"}).json()
    assert updated["title"] == "新標題" and updated["description"] == "- 一\n  - 二" and updated["dueDate"] == "2026-12-31"
    messages = [a["message"] for a in updated["activities"]]
    assert "將標題由「舊標題」改為「新標題」" in messages
    assert "更新了描述" in messages
    assert "將到期日設為 2026-12-31" in messages

    # 沒給的欄位不動；dueDate 給 null 才是清除
    untouched = boss.patch(f"/api/cards/{card['id']}", json={"title": "新標題"}).json()
    assert untouched["dueDate"] == "2026-12-31"
    cleared = boss.patch(f"/api/cards/{card['id']}", json={"dueDate": None}).json()
    assert cleared["dueDate"] is None
    assert cleared["activities"][0]["message"] == "清除了到期日"


def test_update_card_rejects_bad_values(boss):
    card = new_card(boss)
    assert boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-13-45"}).status_code == 422
    assert boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "明天"}).status_code == 422
    assert boss.patch(f"/api/cards/{card['id']}", json={"title": None}).status_code == 422
    assert boss.patch(f"/api/cards/{card['id']}", json={"description": "x" * 20001}).status_code == 422
    assert boss.patch("/api/cards/999999", json={"title": "x"}).status_code == 404


def test_move_card_between_lists_and_within_a_list(boss):
    a = new_card(boss, "A", "維護")
    b = new_card(boss, "B", "維護")
    c = new_card(boss, "C", "維護")
    board = boss.get("/api/board").json()
    develop = next(item["id"] for item in board["lists"] if item["title"] == "開發")
    maintain = next(item["id"] for item in board["lists"] if item["title"] == "維護")

    board = boss.post(f"/api/cards/{c['id']}/move", json={"listId": maintain, "index": 0}).json()
    assert card_titles(board, "維護") == ["C", "A", "B"]
    board = boss.post(f"/api/cards/{a['id']}/move", json={"listId": develop, "index": 0}).json()
    assert card_titles(board, "維護") == ["C", "B"]
    assert card_titles(board, "開發") == ["A"]
    detail = boss.get(f"/api/cards/{a['id']}").json()
    assert detail["listTitle"] == "開發"
    assert detail["activities"][0]["message"] == "將這張卡片從「維護」移到「開發」"
    # index 超過長度＝放到最後
    board = boss.post(f"/api/cards/{c['id']}/move", json={"listId": develop, "index": 50}).json()
    assert card_titles(board, "開發") == ["A", "C"]
    assert boss.post(f"/api/cards/{c['id']}/move", json={"listId": 999999, "index": 0}).status_code == 404
    assert boss.post(f"/api/cards/{c['id']}/move", json={"listId": develop, "index": -1}).status_code == 422


def test_positions_stay_contiguous_after_moves_and_deletes(boss, admin_db):
    cards = [new_card(boss, f"卡{i}", "研究") for i in range(4)]
    boss.delete(f"/api/cards/{cards[1]['id']}")
    board = boss.get("/api/board").json()
    maintain = next(item["id"] for item in board["lists"] if item["title"] == "維護")
    boss.post(f"/api/cards/{cards[0]['id']}/move", json={"listId": maintain, "index": 0})
    cur = admin_db.cursor()
    cur.execute("SELECT list_id, array_agg(position ORDER BY position) FROM todo_test.cards GROUP BY list_id ORDER BY list_id")
    for _list_id, positions in cur.fetchall():
        assert positions == list(range(len(positions)))


def test_delete_card_removes_it_and_everything_attached(boss, admin_db):
    card = new_card(boss, "要刪的卡片")
    boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "清單"})
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": "留言"})
    boss.post(f"/api/cards/{card['id']}/attachments?name=a.txt", content=b"hello")
    assert boss.delete(f"/api/cards/{card['id']}").status_code == 200
    assert boss.get(f"/api/cards/{card['id']}").status_code == 404
    cur = admin_db.cursor()
    for table in ("checklists", "comments", "attachments", "activities"):
        cur.execute(f"SELECT count(*) FROM todo_test.{table}")
        assert cur.fetchone()[0] == 0, table
    assert boss.delete(f"/api/cards/{card['id']}").status_code == 404


def test_revision_bumps_on_every_write_and_not_on_reads(boss, admin_db):
    before = boss.get("/api/board/revision").json()["revision"]
    boss.get("/api/board")
    boss.get("/api/me")
    assert boss.get("/api/board/revision").json()["revision"] == before
    card = new_card(boss)
    after_create = boss.get("/api/board/revision").json()["revision"]
    assert after_create > before
    boss.patch(f"/api/cards/{card['id']}", json={"title": "改名"})
    assert boss.get("/api/board/revision").json()["revision"] > after_create
    assert boss.get("/api/board").json()["revision"] == revision(admin_db)


def test_failed_write_does_not_leave_a_half_done_change(boss, admin_db):
    """寫入失敗（例如卡片不存在）整筆回復，修訂號也不會多跳。"""
    before = revision(admin_db)
    assert boss.post("/api/cards/999999/comments", json={"body": "x"}).status_code == 404
    assert revision(admin_db) == before


def test_board_summary_carries_what_the_card_face_needs(boss):
    card = new_card(boss, "會議記錄", "維護")
    label = boss.post("/api/labels", json={"boardId": 1, "name": "緊急", "color": "red"}).json()["labels"][0]
    boss.put(f"/api/cards/{card['id']}/labels", json={"labelIds": [label["id"]]})
    checklist = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "待辦"}).json()["checklists"][0]
    first = boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": "一"}).json()["itemId"]
    boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": "二"})
    boss.patch(f"/api/items/{first}", json={"done": True})
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": "留言"})
    boss.post(f"/api/cards/{card['id']}/attachments?name=a.txt", content=b"x")
    boss.patch(f"/api/cards/{card['id']}", json={"description": "說明", "dueDate": "2026-12-31"})

    summary = next(item for item in boss.get("/api/board").json()["lists"] if item["title"] == "維護")["cards"][0]
    assert summary == {
        "id": card["id"], "title": "會議記錄", "done": False, "dueDate": "2026-12-31", "dates": [], "hasDescription": True, "labelIds": [label["id"]],
        "members": [], "checklist": {"done": 1, "total": 2}, "attachmentCount": 1, "commentCount": 1, "source": None,
    }
