"""卡片細節：標籤、成員、待辦清單、留言、活動紀錄。"""

from tests.conftest import new_card


def activity_messages(client, card_id):
    return [a["message"] for a in client.get(f"/api/cards/{card_id}").json()["activities"]]


# ── 標籤 ────────────────────────────────────────────────────────────────

def test_label_crud_and_uniqueness(boss):
    board = boss.post("/api/labels", json={"boardId": 1, "name": "緊急", "color": "red"}).json()
    assert [(l["name"], l["color"]) for l in board["labels"]] == [("緊急", "red")]
    label_id = board["labels"][0]["id"]
    assert boss.post("/api/labels", json={"boardId": 1, "name": " 緊急 ", "color": "blue"}).status_code == 409
    assert boss.post("/api/labels", json={"boardId": 1, "name": "x", "color": "magenta"}).status_code == 422
    board = boss.patch(f"/api/labels/{label_id}", json={"name": "很急", "color": "orange"}).json()
    assert (board["labels"][0]["name"], board["labels"][0]["color"]) == ("很急", "orange")
    assert boss.patch("/api/labels/999999", json={"name": "沒有"}).status_code == 404
    board = boss.delete(f"/api/labels/{label_id}").json()
    assert board["labels"] == []


def test_card_labels_set_and_activity(boss):
    card = new_card(boss)
    boss.post("/api/labels", json={"boardId": 1, "name": "緊急", "color": "red"})
    labels = boss.post("/api/labels", json={"boardId": 1, "name": "研究", "color": "blue"}).json()["labels"]
    red = next(label for label in labels if label["name"] == "緊急")
    blue = next(label for label in labels if label["name"] == "研究")
    result = boss.put(f"/api/cards/{card['id']}/labels", json={"labelIds": [red["id"], blue["id"]]}).json()
    assert sorted(result["labelIds"]) == sorted([red["id"], blue["id"]])
    result = boss.put(f"/api/cards/{card['id']}/labels", json={"labelIds": [blue["id"]]}).json()
    assert result["labelIds"] == [blue["id"]]
    messages = activity_messages(boss, card["id"])
    assert "加上了標籤「緊急」" in messages and "移除了標籤「緊急」" in messages
    assert boss.put(f"/api/cards/{card['id']}/labels", json={"labelIds": [999999]}).status_code == 404


def test_deleting_a_label_removes_it_from_cards(boss):
    card = new_card(boss)
    label = boss.post("/api/labels", json={"boardId": 1, "name": "暫時", "color": "gray"}).json()["labels"][0]
    boss.put(f"/api/cards/{card['id']}/labels", json={"labelIds": [label["id"]]})
    boss.delete(f"/api/labels/{label['id']}")
    assert boss.get(f"/api/cards/{card['id']}").json()["labelIds"] == []


# ── 成員 ────────────────────────────────────────────────────────────────

def test_members_come_from_iam_directory(boss, fake_iam):
    card = new_card(boss)
    directory = boss.get("/api/directory").json()["users"]
    assert [u["username"] for u in directory] == ["boss", "staff", "viewer"]  # 管理部在前，停用的不列
    assert directory[0]["isAdmin"] is True

    result = boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff", "BOSS"]}).json()
    assert result["members"] == [{"username": "boss", "name": "管理部主管"}, {"username": "staff", "name": "管理部同仁"}]
    result = boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff"]}).json()
    assert [m["username"] for m in result["members"]] == ["staff"]
    messages = activity_messages(boss, card["id"])
    assert "將 管理部主管 加入這張卡片" in messages and "將 管理部主管 從這張卡片移除" in messages


def test_members_must_exist_in_the_directory(boss, fake_iam):
    card = new_card(boss)
    refused = boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["stranger", "gone"]})
    assert refused.status_code == 422 and "gone" in refused.json()["detail"] and "stranger" in refused.json()["detail"]
    assert boss.get(f"/api/cards/{card['id']}").json()["members"] == []


def test_iam_down_blocks_only_adding_members(boss, fake_iam):
    card = new_card(boss)
    boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff"]})
    fake_iam.fail = True
    from backend import iam_directory

    iam_directory.clear_cache()
    refused = boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff", "boss"]})
    assert refused.status_code == 503 and "中央 IAM" in refused.json()["detail"]
    # 看板、卡片、移除成員都不依賴中央 IAM
    assert boss.get("/api/board").status_code == 200
    assert boss.get(f"/api/cards/{card['id']}").json()["members"][0]["name"] == "管理部同仁"
    assert boss.put(f"/api/cards/{card['id']}/members", json={"usernames": []}).status_code == 200


def test_directory_is_cached_for_a_minute(boss, fake_iam):
    boss.get("/api/directory")
    boss.get("/api/directory")
    assert fake_iam.calls == 1


# ── 待辦清單 ────────────────────────────────────────────────────────────

def test_checklist_lifecycle(boss):
    card = new_card(boss)
    detail = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "上線前檢查"}).json()
    checklist = detail["checklists"][0]
    added = boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": "跑測試"}).json()
    boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": "部署"})
    detail = boss.patch(f"/api/items/{added['itemId']}", json={"done": True}).json()
    assert [(i["text"], i["done"]) for i in detail["checklists"][0]["items"]] == [("跑測試", True), ("部署", False)]
    detail = boss.patch(f"/api/items/{added['itemId']}", json={"text": "跑完整測試", "done": False}).json()
    assert detail["checklists"][0]["items"][0] == {"id": added["itemId"], "text": "跑完整測試", "done": False}
    detail = boss.patch(f"/api/checklists/{checklist['id']}", json={"title": "發布清單"}).json()
    assert detail["checklists"][0]["title"] == "發布清單"
    detail = boss.delete(f"/api/items/{added['itemId']}").json()
    assert [i["text"] for i in detail["checklists"][0]["items"]] == ["部署"]
    detail = boss.delete(f"/api/checklists/{checklist['id']}").json()
    assert detail["checklists"] == []
    messages = activity_messages(boss, card["id"])
    assert "新增了待辦清單「上線前檢查」" in messages
    assert "完成了待辦事項「跑測試」（上線前檢查）" in messages
    assert "將待辦事項「跑測試」改回未完成（上線前檢查）" in messages
    assert "刪除了待辦清單「發布清單」" in messages


def test_checklist_validation_and_missing_targets(boss):
    card = new_card(boss)
    assert boss.post(f"/api/cards/{card['id']}/checklists", json={"title": " "}).status_code == 422
    assert boss.post("/api/cards/999999/checklists", json={"title": "x"}).status_code == 404
    assert boss.post("/api/checklists/999999/items", json={"text": "x"}).status_code == 404
    assert boss.patch("/api/items/999999", json={"done": True}).status_code == 404
    checklist = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "清單"}).json()["checklists"][0]
    assert boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": "x" * 501}).status_code == 422


def two_checklists(boss, texts_a, texts_b=()):
    card = new_card(boss)
    ids = []
    for title, texts in (("清單甲", texts_a), ("清單乙", texts_b)):
        checklist = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": title}).json()["checklists"][-1]
        ids.append((checklist["id"], [boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": t}).json()["itemId"] for t in texts]))
    return card, ids


def item_texts(detail):
    return [[i["text"] for i in c["items"]] for c in detail["checklists"]]


def test_item_reorder_within_a_checklist(boss):
    card, [(list_a, (a1, a2, a3)), _] = two_checklists(boss, ["一", "二", "三"])
    detail = boss.post(f"/api/items/{a3}/move", json={"checklistId": list_a, "index": 0}).json()
    assert item_texts(detail)[0] == ["三", "一", "二"]
    detail = boss.post(f"/api/items/{a3}/move", json={"checklistId": list_a, "index": 99}).json()   # 超過尾端 = 放最後
    assert item_texts(detail)[0] == ["一", "二", "三"]
    detail = boss.post(f"/api/items/{a1}/move", json={"checklistId": list_a, "index": 1}).json()
    assert item_texts(detail)[0] == ["二", "一", "三"]
    # 順序存起來了：重新讀一次還是這樣；新增的項目接在最後
    boss.post(f"/api/checklists/{list_a}/items", json={"text": "四"})
    assert item_texts(boss.get(f"/api/cards/{card['id']}").json())[0] == ["二", "一", "三", "四"]
    # 只換順序不寫活動紀錄
    assert not any("移到" in m for m in activity_messages(boss, card["id"]))


def test_item_moves_to_another_checklist_and_keeps_done_state(boss):
    card, [(list_a, (a1, a2, a3)), (list_b, (b1,))] = two_checklists(boss, ["一", "二", "三"], ["乙一"])
    boss.patch(f"/api/items/{a2}", json={"done": True})
    detail = boss.post(f"/api/items/{a2}/move", json={"checklistId": list_b, "index": 0}).json()
    assert item_texts(detail) == [["一", "三"], ["二", "乙一"]]
    assert detail["checklists"][1]["items"][0]["done"] is True
    detail = boss.post(f"/api/items/{a1}/move", json={"checklistId": list_b, "index": 5}).json()
    assert item_texts(detail) == [["三"], ["二", "乙一", "一"]]
    assert "將待辦事項「二」從「清單甲」移到「清單乙」" in activity_messages(boss, card["id"])
    # 來源清單的順序補齊：再新增一筆會接在「三」後面，不會跟別人撞位置
    boss.post(f"/api/checklists/{list_a}/items", json={"text": "新"})
    assert item_texts(boss.get(f"/api/cards/{card['id']}").json())[0] == ["三", "新"]
    # 移到清空的清單
    detail = boss.post(f"/api/items/{a3}/move", json={"checklistId": list_b, "index": 0}).json()
    detail = boss.post(f"/api/items/{b1}/move", json={"checklistId": list_a, "index": 0}).json()
    assert item_texts(detail) == [["乙一", "新"], ["三", "二", "一"]]


def checklist_titles(detail):
    return [c["title"] for c in detail["checklists"]]


def test_checklists_reorder_keeping_items_and_ticks(boss):
    """待辦清單（大代辦事項）換順序：只換順序，清單裡的項目與勾選都不動；順序存起來；新增的清單接在最後；不寫活動紀錄。"""
    card = new_card(boss)
    ids = {}
    for title in ("甲", "乙", "丙"):
        checklist = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": title}).json()["checklists"][-1]
        ids[title] = checklist["id"]
        item = boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": f"{title}的項目"}).json()["itemId"]
        if title == "丙":
            boss.patch(f"/api/items/{item}", json={"done": True})
    detail = boss.post(f"/api/checklists/{ids['丙']}/move", json={"index": 0}).json()
    assert checklist_titles(detail) == ["丙", "甲", "乙"]
    assert [i["text"] for i in detail["checklists"][0]["items"]] == ["丙的項目"] and detail["checklists"][0]["items"][0]["done"] is True
    detail = boss.post(f"/api/checklists/{ids['丙']}/move", json={"index": 99}).json()   # 超過尾端 = 放最後
    assert checklist_titles(detail) == ["甲", "乙", "丙"]
    detail = boss.post(f"/api/checklists/{ids['甲']}/move", json={"index": 1}).json()
    assert checklist_titles(detail) == ["乙", "甲", "丙"]
    boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "丁"})
    assert checklist_titles(boss.get(f"/api/cards/{card['id']}").json()) == ["乙", "甲", "丙", "丁"], "順序存起來了，新增的接在最後"
    assert not any("移" in m or "順序" in m for m in activity_messages(boss, card["id"])), "只換順序不寫活動紀錄"
    # 刪掉中間的一份之後，順序還是連續的，再新增不會跟別人撞位置
    boss.delete(f"/api/checklists/{ids['甲']}")
    boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "戊"})
    assert checklist_titles(boss.get(f"/api/cards/{card['id']}").json()) == ["乙", "丙", "丁", "戊"]


def test_checklist_move_validation_and_permissions(boss, viewer):
    card = new_card(boss)
    first = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "甲"}).json()["checklists"][0]["id"]
    assert boss.post("/api/checklists/999999/move", json={"index": 0}).status_code == 404
    assert boss.post(f"/api/checklists/{first}/move", json={"index": -1}).status_code == 422
    assert boss.post(f"/api/checklists/{first}/move", json={}).status_code == 422
    assert viewer.post(f"/api/checklists/{first}/move", json={"index": 0}).status_code == 403, "唯讀的人不能換順序"


def test_item_move_validation(boss):
    card, [(list_a, (a1,)), _] = two_checklists(boss, ["一"])
    _, [(other_list, _items), _unused] = two_checklists(boss, [])   # 另一張卡片的清單
    assert boss.post(f"/api/items/{a1}/move", json={"checklistId": other_list, "index": 0}).status_code == 422   # 不同卡片
    assert boss.post("/api/items/999999/move", json={"checklistId": list_a, "index": 0}).status_code == 404
    assert boss.post(f"/api/items/{a1}/move", json={"checklistId": 999999, "index": 0}).status_code == 404
    assert boss.post(f"/api/items/{a1}/move", json={"checklistId": list_a, "index": -1}).status_code == 422
    assert boss.post(f"/api/items/{a1}/move", json={"checklistId": list_a}).status_code == 422
    assert boss.post(f"/api/items/{a1}/move", json={"checklistId": list_a, "index": 0, "extra": 1}).status_code == 422


def test_viewer_cannot_reorder_items(boss, viewer):
    card, [(list_a, (a1, a2)), _] = two_checklists(boss, ["一", "二"])
    assert viewer.post(f"/api/items/{a2}/move", json={"checklistId": list_a, "index": 0}).status_code == 403
    assert item_texts(boss.get(f"/api/cards/{card['id']}").json())[0] == ["一", "二"]


def test_toggling_done_twice_does_not_duplicate_activity(boss):
    card = new_card(boss)
    checklist = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "清單"}).json()["checklists"][0]
    item = boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": "事項"}).json()["itemId"]
    boss.patch(f"/api/items/{item}", json={"done": True})
    boss.patch(f"/api/items/{item}", json={"done": True})
    assert sum("完成了待辦事項" in m for m in activity_messages(boss, card["id"])) == 1


# ── 留言 ────────────────────────────────────────────────────────────────

def test_comments_newest_first_and_only_author_edits(boss, staff):
    card = new_card(boss)
    first = boss.post(f"/api/cards/{card['id']}/comments", json={"body": "11/9\n- 缺產品名稱"}).json()
    second = staff.post(f"/api/cards/{card['id']}/comments", json={"body": "10/27 還在等業務給資料"}).json()
    assert [c["body"] for c in second["comments"]] == ["10/27 還在等業務給資料", "11/9\n- 缺產品名稱"]
    assert second["comments"][0]["authorName"] == "管理部同仁"
    mine = first["comments"][0]
    assert staff.patch(f"/api/comments/{mine['id']}", json={"body": "偷改"}).status_code == 403
    edited = boss.patch(f"/api/comments/{mine['id']}", json={"body": "11/9 更新"}).json()
    assert next(c for c in edited["comments"] if c["id"] == mine["id"])["editedAt"] is not None
    # 管理部都能刪留言（包含別人的）
    deleted = staff.delete(f"/api/comments/{mine['id']}").json()
    assert [c["authorUsername"] for c in deleted["comments"]] == ["staff"]
    assert boss.post(f"/api/cards/{card['id']}/comments", json={"body": "  "}).status_code == 422
    assert boss.post(f"/api/cards/{card['id']}/comments", json={"body": "x" * 5001}).status_code == 422
    assert boss.patch("/api/comments/999999", json={"body": "x"}).status_code == 404


def test_viewer_sees_comments_and_activities_but_cannot_add(boss, viewer):
    card = new_card(boss)
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": "進度更新"})
    detail = viewer.get(f"/api/cards/{card['id']}").json()
    assert detail["comments"][0]["body"] == "進度更新" and detail["activities"]
    assert viewer.post(f"/api/cards/{card['id']}/comments", json={"body": "我也想留言"}).status_code == 403
