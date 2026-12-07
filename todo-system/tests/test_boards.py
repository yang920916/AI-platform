"""多看板：新增／改名／排序／刪除、每個看板自己的列表與標籤、可見性（全公司／僅管理部）。"""

import pytest

from tests.conftest import default_board_id, make_board, new_card

REF = "REQ-2026-0001"


def board_titles(payload):
    return [board["title"] for board in payload["boards"]]


def lists_of(payload):
    return [item["title"] for item in payload["lists"]]


# ── 看板本身 ────────────────────────────────────────────────────────────

def test_the_first_board_is_the_existing_one(boss):
    payload = boss.get("/api/board").json()
    assert board_titles(payload) == ["開發紀錄"]
    assert payload["boards"][0] == {"id": 1, "title": "開發紀錄", "visibility": "all", "cardCount": 0}
    assert payload["boardId"] == 1 and lists_of(payload) == ["維護", "開發", "研究", "需求提報系統"]


def test_create_board_defaults_to_admin_only_and_starts_empty(boss, viewer):
    response = boss.post("/api/boards", json={"title": "  開會與議程  "})
    assert response.status_code == 201
    payload = response.json()
    assert board_titles(payload) == ["開發紀錄", "開會與議程"]
    assert payload["boardId"] == 2 and payload["lists"] == [] and payload["labels"] == []
    assert payload["boards"][1]["visibility"] == "admin", "新看板預設只有管理部看得到"
    assert board_titles(viewer.get("/api/board").json()) == ["開發紀錄"], "一般使用者看不到僅管理部的看板"


def test_create_board_can_be_public_from_the_start(boss, viewer):
    make_board(boss, "公開的", "all")
    assert board_titles(viewer.get("/api/board").json()) == ["開發紀錄", "公開的"]


def test_board_validation(boss):
    assert boss.post("/api/boards", json={"title": "   "}).status_code == 422
    assert boss.post("/api/boards", json={"title": "x" * 61}).status_code == 422
    assert boss.post("/api/boards", json={"title": "ok", "visibility": "everyone"}).status_code == 422
    assert boss.post("/api/boards", json={"title": "ok", "extra": 1}).status_code == 422
    assert boss.patch("/api/boards/1", json={"visibility": "x"}).status_code == 422
    assert boss.patch("/api/boards/999", json={"title": "x"}).status_code == 404


def test_rename_toggle_visibility_and_reorder(boss, viewer):
    meeting = make_board(boss, "開會")
    plan = make_board(boss, "規劃")
    assert boss.patch(f"/api/boards/{meeting}", json={"title": "📅 開會"}).json()["boards"][1]["title"] == "📅 開會"
    payload = boss.patch(f"/api/boards/{meeting}", json={"visibility": "all"}).json()
    assert payload["boards"][1]["visibility"] == "all"
    assert board_titles(viewer.get("/api/board").json()) == ["開發紀錄", "📅 開會"]
    payload = boss.post(f"/api/boards/{plan}/move", json={"index": 0}).json()
    assert board_titles(payload) == ["規劃", "開發紀錄", "📅 開會"]
    assert boss.post(f"/api/boards/{plan}/move", json={"index": 99}).json()["boards"][-1]["title"] == "規劃"
    # 只改其中一個欄位，另一個不動
    assert boss.patch(f"/api/boards/{meeting}", json={"title": "開會紀錄"}).json()["boards"][1]["visibility"] == "all"


def test_delete_board_rules(boss, admin_db):
    # 有系統列表（需求提報同步的落點）的看板不能刪
    refused = boss.delete("/api/boards/1")
    assert refused.status_code == 409 and "系統使用" in refused.json()["detail"]
    # 有卡片的看板不能刪
    busy = make_board(boss, "有卡片")
    lst = boss.post("/api/lists", json={"boardId": busy, "title": "待辦"}).json()["lists"][0]["id"]
    card = boss.post("/api/cards", json={"listId": lst, "title": "還在用"}).json()
    refused = boss.delete(f"/api/boards/{busy}")
    assert refused.status_code == 409 and "還有卡片" in refused.json()["detail"]
    # 清掉卡片後可以刪，空列表與標籤一併刪除，回傳第一個看板
    boss.post("/api/labels", json={"boardId": busy, "name": "暫時", "color": "gray"})
    boss.delete(f"/api/cards/{card['id']}")
    payload = boss.delete(f"/api/boards/{busy}").json()
    assert board_titles(payload) == ["開發紀錄"] and payload["boardId"] == 1
    cur = admin_db.cursor()
    for table in ("lists", "labels"):
        cur.execute(f"SELECT count(*) FROM todo_test.{table} WHERE board_id = %s", (busy,))
        assert cur.fetchone()[0] == 0, table
    assert boss.delete(f"/api/boards/{busy}").status_code == 404


def test_board_positions_stay_contiguous(boss, admin_db):
    ids = [make_board(boss, f"看板{i}") for i in range(3)]
    boss.delete(f"/api/boards/{ids[1]}")
    cur = admin_db.cursor()
    cur.execute("SELECT array_agg(position ORDER BY position) FROM todo_test.boards")
    assert cur.fetchone()[0] == [0, 1, 2]


# ── 每個看板各自的列表與標籤 ─────────────────────────────────────────────

def test_each_board_has_its_own_lists_and_cards(boss):
    meeting = make_board(boss, "開會")
    boss.post("/api/lists", json={"boardId": meeting, "title": "議程"})
    payload = boss.post("/api/lists", json={"boardId": meeting, "title": "會議紀錄"}).json()
    assert lists_of(payload) == ["議程", "會議紀錄"]
    agenda = payload["lists"][0]["id"]
    boss.post("/api/cards", json={"listId": agenda, "title": "週會 11/10"})
    dev = boss.get("/api/board", params={"boardId": 1}).json()
    assert lists_of(dev) == ["維護", "開發", "研究", "需求提報系統"] and all(item["cards"] == [] for item in dev["lists"])
    meeting_payload = boss.get("/api/board", params={"boardId": meeting}).json()
    assert [c["title"] for c in meeting_payload["lists"][0]["cards"]] == ["週會 11/10"]
    counts = {board["title"]: board["cardCount"] for board in meeting_payload["boards"]}
    assert counts == {"開發紀錄": 0, "開會": 1}


def test_list_operations_stay_within_their_board(boss):
    a, b = make_board(boss, "甲"), make_board(boss, "乙")
    for board in (a, b):
        for title in ("一", "二", "三"):
            payload = boss.post("/api/lists", json={"boardId": board, "title": title}).json()
    first_of_a = boss.get("/api/board", params={"boardId": a}).json()["lists"][0]["id"]
    moved = boss.post(f"/api/lists/{first_of_a}/move", json={"index": 2}).json()
    assert moved["boardId"] == a and lists_of(moved) == ["二", "三", "一"]
    assert lists_of(boss.get("/api/board", params={"boardId": b}).json()) == ["一", "二", "三"], "另一個看板的排序不受影響"
    deleted = boss.delete(f"/api/lists/{first_of_a}").json()
    assert deleted["boardId"] == a and lists_of(deleted) == ["二", "三"]
    assert boss.post("/api/lists", json={"boardId": 999, "title": "x"}).status_code == 404
    assert boss.post("/api/lists", json={"title": "沒指定看板"}).status_code == 422


def test_labels_belong_to_one_board(boss):
    meeting = make_board(boss, "開會")
    boss.post("/api/labels", json={"boardId": 1, "name": "緊急", "color": "red"})
    payload = boss.post("/api/labels", json={"boardId": meeting, "name": "緊急", "color": "blue"}).json()
    assert [(l["name"], l["color"]) for l in payload["labels"]] == [("緊急", "blue")], "不同看板可以有同名標籤"
    assert [l["name"] for l in boss.get("/api/board", params={"boardId": 1}).json()["labels"]] == ["緊急"]
    assert boss.post("/api/labels", json={"boardId": meeting, "name": "緊急", "color": "red"}).status_code == 409
    assert boss.post("/api/labels", json={"boardId": 999, "name": "x", "color": "red"}).status_code == 404


def test_cannot_use_another_boards_label_on_a_card(boss):
    meeting = make_board(boss, "開會")
    meeting_label = boss.post("/api/labels", json={"boardId": meeting, "name": "議程", "color": "teal"}).json()["labels"][0]
    card = new_card(boss, "開發卡片", "開發")
    refused = boss.put(f"/api/cards/{card['id']}/labels", json={"labelIds": [meeting_label["id"]]})
    assert refused.status_code == 404 and "不屬於這張卡片的看板" in refused.json()["detail"]
    assert boss.get(f"/api/cards/{card['id']}").json()["labelIds"] == []


def test_deleting_a_label_returns_its_own_board(boss):
    meeting = make_board(boss, "開會")
    label = boss.post("/api/labels", json={"boardId": meeting, "name": "議程", "color": "teal"}).json()["labels"][0]
    payload = boss.delete(f"/api/labels/{label['id']}").json()
    assert payload["boardId"] == meeting and payload["labels"] == []
    renamed = boss.post("/api/labels", json={"boardId": meeting, "name": "新", "color": "pink"}).json()["labels"][0]
    assert boss.patch(f"/api/labels/{renamed['id']}", json={"color": "green"}).json()["boardId"] == meeting


def test_cards_move_only_within_their_board(boss):
    meeting = make_board(boss, "開會")
    meeting_list = boss.post("/api/lists", json={"boardId": meeting, "title": "議程"}).json()["lists"][0]["id"]
    card = new_card(boss, "開發卡片", "開發")
    refused = boss.post(f"/api/cards/{card['id']}/move", json={"listId": meeting_list, "index": 0})
    assert refused.status_code == 422 and "同一個看板" in refused.json()["detail"]
    assert boss.get(f"/api/cards/{card['id']}").json()["listTitle"] == "開發"
    develop = next(l["id"] for l in boss.get("/api/board").json()["lists"] if l["title"] == "維護")
    assert boss.post(f"/api/cards/{card['id']}/move", json={"listId": develop, "index": 0}).json()["boardId"] == 1


def test_card_knows_its_board(boss):
    meeting = make_board(boss, "開會")
    lst = boss.post("/api/lists", json={"boardId": meeting, "title": "議程"}).json()["lists"][0]["id"]
    card = boss.post("/api/cards", json={"listId": lst, "title": "週會"}).json()
    assert card["boardId"] == meeting
    assert boss.delete(f"/api/cards/{card['id']}").json()["boardId"] == meeting
    assert new_card(boss, "開發")["boardId"] == 1


def test_unknown_board_is_404(boss):
    assert boss.get("/api/board", params={"boardId": 999}).status_code == 404
    assert boss.get("/api/board", params={"boardId": "abc"}).status_code == 422


# ── 可見性：一般使用者看不到僅管理部的看板（連存在都不透露） ───────────────

@pytest.fixture
def private_board(boss):
    board = make_board(boss, "管理部會議", "admin")
    lst = boss.post("/api/lists", json={"boardId": board, "title": "議程"}).json()["lists"][0]["id"]
    card = boss.post("/api/cards", json={"listId": lst, "title": "人事異動討論"}).json()
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": "不要讓別人知道"})
    boss.post(f"/api/cards/{card['id']}/attachments?name=minutes.txt", content=b"secret minutes")
    return {"board": board, "list": lst, "card": boss.get(f"/api/cards/{card['id']}").json()}


def test_viewer_cannot_see_a_private_board_or_its_contents(boss, viewer, private_board):
    board, card = private_board["board"], private_board["card"]
    assert board_titles(viewer.get("/api/board").json()) == ["開發紀錄"]
    hidden = viewer.get("/api/board", params={"boardId": board})
    assert hidden.status_code == 404 and "人事異動" not in hidden.text
    assert viewer.get(f"/api/cards/{card['id']}").status_code == 404
    assert viewer.get(f"/api/attachments/{card['attachments'][0]['id']}").status_code == 404
    # 管理部都看得到
    assert board_titles(boss.get("/api/board").json()) == ["開發紀錄", "管理部會議"]
    assert boss.get(f"/api/cards/{card['id']}").status_code == 200
    assert boss.get(f"/api/attachments/{card['attachments'][0]['id']}").content == b"secret minutes"


def test_private_board_counts_are_not_leaked_to_viewers(boss, viewer, private_board):
    payload = viewer.get("/api/board").json()
    assert [(b["title"], b["cardCount"]) for b in payload["boards"]] == [("開發紀錄", 0)]
    assert "管理部會議" not in str(payload) and "人事異動" not in str(payload)


def test_going_public_shows_the_board_and_going_private_hides_it_again(boss, viewer, private_board):
    board, card = private_board["board"], private_board["card"]
    boss.patch(f"/api/boards/{board}", json={"visibility": "all"})
    assert viewer.get("/api/board", params={"boardId": board}).status_code == 200
    assert viewer.get(f"/api/cards/{card['id']}").json()["title"] == "人事異動討論"
    boss.patch(f"/api/boards/{board}", json={"visibility": "admin"})
    assert viewer.get(f"/api/cards/{card['id']}").status_code == 404


def test_viewer_sees_nothing_when_every_board_is_admin_only(boss, viewer):
    boss.patch("/api/boards/1", json={"visibility": "admin"})
    payload = viewer.get("/api/board").json()
    assert payload["boardId"] is None and payload["boards"] == [] and payload["lists"] == []
    assert boss.get("/api/board").json()["boardId"] == 1


def test_request_cards_on_a_private_board_are_hidden_from_viewers_too(boss, viewer, fake_portal):
    from backend.request_sync import runner

    fake_portal.request()
    assert runner.run_once()["created"] == 1
    request_list = next(l for l in boss.get("/api/board").json()["lists"] if l["systemKey"])
    card_id = request_list["cards"][0]["id"]
    assert viewer.get(f"/api/cards/{card_id}").status_code == 200
    boss.patch("/api/boards/1", json={"visibility": "admin"})
    assert viewer.get(f"/api/cards/{card_id}").status_code == 404
    from backend.config import config

    config.user_sees_request_details = True
    try:
        assert viewer.get(f"/api/cards/{card_id}/source-attachments/11").status_code == 404
    finally:
        config.user_sees_request_details = False
    assert boss.get(f"/api/cards/{card_id}/source-attachments/11").status_code == 200


def test_request_sync_still_lands_on_the_system_list_with_several_boards(boss, fake_portal):
    from backend.request_sync import runner

    make_board(boss, "開會")
    fake_portal.request()
    assert runner.run_once()["created"] == 1
    payload = boss.get("/api/board", params={"boardId": 1}).json()
    assert [c["title"] for l in payload["lists"] if l["systemKey"] for c in l["cards"]] == ["出貨提醒自動化"]
    card = boss.get(f"/api/cards/{payload['lists'][3]['cards'][0]['id']}").json()
    assert card["boardId"] == 1


def test_default_board_id_helper(boss):
    assert default_board_id(boss) == 1
