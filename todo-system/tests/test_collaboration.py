"""協作功能：卡片核取完成、留言回覆、表情、@提及、站內通知、大頭照。

全部走真實的 API 與真實的資料庫（不重寫任何邏輯）；中央 IAM 用 conftest 的假伺服器（真的走 HTTP）。
"""

from backend import iam_directory
from tests.conftest import make_board, make_client, new_card

PNG = b"\x89PNG\r\n\x1a\n" + b"tiny-avatar"


def mention(name, username):
    return f"@[{name}](u:{username})"


def comment(client, card_id, body, parent=None):
    payload = {"body": body} if parent is None else {"body": body, "parentId": parent}
    response = client.post(f"/api/cards/{card_id}/comments", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["comments"][0]  # 最新的留言排最前面


def inbox(client):
    response = client.get("/api/notifications")
    assert response.status_code == 200, response.text
    return response.json()


def kinds(client):
    return [item["kind"] for item in inbox(client)["items"]]


# ── 卡片核取完成 ────────────────────────────────────────────────────────

def test_card_can_be_checked_off_and_unchecked(boss, viewer):
    card = new_card(boss, "寫企劃書")
    assert card["done"] is False and card["doneAt"] is None

    done = boss.patch(f"/api/cards/{card['id']}", json={"done": True}).json()
    assert done["done"] is True and done["doneAt"] and done["doneBy"] == "boss"
    assert done["activities"][0]["message"] == "將這張卡片標示為完成"
    summary = next(c for l in boss.get("/api/board").json()["lists"] for c in l["cards"] if c["id"] == card["id"])
    assert summary["done"] is True, "小卡片本身也看得到完成狀態"
    assert viewer.get(f"/api/cards/{card['id']}").json()["done"] is True

    count = len(done["activities"])
    again = boss.patch(f"/api/cards/{card['id']}", json={"done": True}).json()
    assert len(again["activities"]) == count, "重複核取同一個狀態不會多一筆活動"

    undone = boss.patch(f"/api/cards/{card['id']}", json={"done": False}).json()
    assert undone["done"] is False and undone["doneAt"] is None and undone["doneBy"] is None
    assert undone["activities"][0]["message"] == "取消了這張卡片的完成標示"


def test_only_admins_can_check_a_card_and_the_value_must_be_a_boolean(boss, viewer):
    card = new_card(boss)
    assert viewer.patch(f"/api/cards/{card['id']}", json={"done": True}).status_code == 403
    assert boss.patch(f"/api/cards/{card['id']}", json={"done": None}).status_code == 422
    assert boss.patch(f"/api/cards/{card['id']}", json={"done": "yes"}).status_code == 422
    assert boss.get(f"/api/cards/{card['id']}").json()["done"] is False


# ── 回覆 ────────────────────────────────────────────────────────────────

def test_reply_points_at_its_parent_and_survives_the_parent_being_deleted(boss, staff):
    card = new_card(boss)
    top = comment(boss, card["id"], "請問進度？")
    reply = comment(staff, card["id"], "這週完成", parent=top["id"])
    assert top["parentId"] is None and reply["parentId"] == top["id"]

    assert boss.delete(f"/api/comments/{top['id']}").status_code == 200
    after = boss.get(f"/api/cards/{card['id']}").json()["comments"]
    assert [(c["body"], c["parentId"]) for c in after] == [("這週完成", None)], "回覆留著，變成一般留言"


def test_cannot_reply_across_cards_or_to_nothing(boss):
    first, second = new_card(boss, "甲"), new_card(boss, "乙")
    on_first = comment(boss, first["id"], "在甲")
    assert boss.post(f"/api/cards/{second['id']}/comments", json={"body": "跨卡片", "parentId": on_first["id"]}).status_code == 422
    assert boss.post(f"/api/cards/{second['id']}/comments", json={"body": "不存在", "parentId": 999999}).status_code == 404
    assert boss.get(f"/api/cards/{second['id']}").json()["comments"] == []


def test_viewers_cannot_reply(boss, viewer):
    card = new_card(boss)
    top = comment(boss, card["id"], "大家好")
    assert viewer.post(f"/api/cards/{card['id']}/comments", json={"body": "x", "parentId": top["id"]}).status_code == 403


# ── 表情 ────────────────────────────────────────────────────────────────

def react(client, comment_id, emoji, active=True):
    return client.put(f"/api/comments/{comment_id}/reactions", json={"emoji": emoji, "active": active})


def test_reactions_add_and_remove_only_my_own(boss, staff):
    card = new_card(boss)
    top = comment(boss, card["id"], "做好了")
    result = react(staff, top["id"], "👍").json()["comments"][0]
    assert result["reactions"] == [{"emoji": "👍", "users": [{"username": "staff", "name": "管理部同仁"}]}]

    assert react(staff, top["id"], "👍").status_code == 200, "重複加同一個表情不會出錯"
    assert react(boss, top["id"], "👍").json()["comments"][0]["reactions"][0]["users"] == [
        {"username": "staff", "name": "管理部同仁"}, {"username": "boss", "name": "管理部主管"},
    ]
    react(boss, top["id"], "🎉")

    removed = react(staff, top["id"], "👍", active=False).json()["comments"][0]
    assert [(g["emoji"], [u["username"] for u in g["users"]]) for g in removed["reactions"]] == [("👍", ["boss"]), ("🎉", ["boss"])]
    assert react(staff, top["id"], "👍", active=False).status_code == 200, "拿掉沒加過的表情也不會出錯"


def test_reaction_rules(boss, viewer):
    card = new_card(boss)
    top = comment(boss, card["id"], "x")
    assert react(boss, top["id"], "💩").status_code == 422, "只能用清單內的表情"
    assert react(boss, top["id"], "").status_code == 422
    assert react(boss, 999999, "👍").status_code == 404
    assert react(viewer, top["id"], "👍").status_code == 403
    assert boss.get(f"/api/cards/{card['id']}").json()["comments"][0]["reactions"] == []
    assert boss.put(f"/api/comments/{top['id']}/reactions", json={"emoji": "👍"}).status_code == 422


def test_allowed_emoji_list_comes_from_the_server(boss):
    me = boss.get("/api/me").json()
    assert "👍" in me["reactionEmojis"] and "💩" not in me["reactionEmojis"]
    card = new_card(boss)
    top = comment(boss, card["id"], "x")
    for emoji in me["reactionEmojis"]:
        assert react(boss, top["id"], emoji).status_code == 200, emoji


# ── 通知 ────────────────────────────────────────────────────────────────

def test_mention_notifies_the_person_and_not_the_author(boss, staff, viewer):
    card = new_card(boss, "月報")
    comment(boss, card["id"], f"{mention('管理部同仁', 'staff')} {mention('一般同仁', 'viewer')} 請看一下，也提到自己 {mention('管理部主管', 'boss')}")
    for person in (staff, viewer):
        notes = inbox(person)
        assert notes["unread"] == 1
        item = notes["items"][0]
        assert (item["kind"], item["cardId"], item["cardTitle"], item["actorUsername"], item["actorName"], item["read"]) == (
            "mention", card["id"], "月報", "boss", "管理部主管", False)
        assert item["message"] == "在留言中提到了你" and item["boardId"] == 1
    assert inbox(boss) == {"items": [], "unread": 0, "avatars": {}}, "自己做的事（包含 @自己）不通知自己"


def test_plain_at_signs_and_broken_tokens_do_nothing(boss, staff):
    card = new_card(boss)
    comment(boss, card["id"], "@staff 你好 @[壞掉](u:) @[x](u:a b) @[](u:staff)")
    assert inbox(staff)["items"] == []


def test_reply_notifies_the_replied_author_once(boss, staff):
    card = new_card(boss)
    top = comment(boss, card["id"], "進度如何？")
    comment(staff, card["id"], "快好了", parent=top["id"])
    assert [(i["kind"], i["actorUsername"]) for i in inbox(boss)["items"]] == [("reply", "staff")]
    comment(staff, card["id"], f"{mention('管理部主管', 'boss')} 補充一下", parent=top["id"])
    assert kinds(boss) == ["mention", "reply"], "回覆裡又 @到同一個人，只算一則（提及），不會重複通知"
    comment(boss, card["id"], "我自己回自己", parent=top["id"])
    assert kinds(boss) == ["mention", "reply"] and inbox(staff)["items"] == []


def test_reaction_notifies_the_comment_author_once_per_emoji(boss, staff):
    card = new_card(boss)
    top = comment(boss, card["id"], "完成了")
    react(boss, top["id"], "👍")
    assert inbox(boss)["items"] == [], "對自己的留言表情不通知自己"
    react(staff, top["id"], "👍")
    react(staff, top["id"], "👍", active=False)
    react(staff, top["id"], "👍")
    react(staff, top["id"], "🎉")
    items = inbox(boss)["items"]
    assert [(i["kind"], i["message"], i["commentId"]) for i in items] == [
        ("reaction", "對你的留言表達了 🎉", top["id"]), ("reaction", "對你的留言表達了 👍", top["id"]),
    ], "拿掉再加回同一個表情不會重複通知"


def test_edit_only_notifies_newly_mentioned_people(boss, staff, viewer):
    card = new_card(boss)
    top = comment(boss, card["id"], f"先請 {mention('管理部同仁', 'staff')}")
    assert inbox(staff)["unread"] == 1
    boss.patch(f"/api/comments/{top['id']}", json={"body": f"{mention('管理部同仁', 'staff')} 和 {mention('一般同仁', 'viewer')}"})
    assert inbox(staff)["unread"] == 1, "之前已經提醒過的人不會再被提醒"
    assert inbox(viewer)["unread"] == 1


def test_card_members_hear_about_changes_and_comments(boss, staff, viewer, fake_iam):
    card = new_card(boss, "上線")
    boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff", "viewer"]})
    assert [(i["kind"], i["message"]) for i in inbox(staff)["items"]] == [("change", "將 一般同仁 加入這張卡片")]
    assert inbox(boss)["items"] == [], "做變動的人自己不會收到通知"

    boss.patch(f"/api/cards/{card['id']}", json={"title": "上線（改期）"})
    boss.patch(f"/api/cards/{card['id']}", json={"done": True})
    items = inbox(staff)["items"]
    assert len(items) == 1 and items[0]["count"] == 4 and items[0]["message"] == "將這張卡片標示為完成", "連續的變動合併成一則，不洗版"
    assert items[0]["cardTitle"] == "上線（改期）", "標題以現在為準"

    comment(boss, card["id"], "已經上線")
    assert kinds(staff) == ["comment", "change"]

    staff.post("/api/notifications/read", json={"all": True})
    boss.patch(f"/api/cards/{card['id']}", json={"done": False})
    assert [(i["kind"], i["read"], i["count"]) for i in inbox(staff)["items"]] == [("change", False, 1), ("comment", True, 1), ("change", True, 4)]


def test_system_changes_reach_card_members_too(boss, fake_iam, fake_portal):
    from backend.request_sync import runner

    fake_portal.request()
    runner.run_once()
    request_card = next(c for l in boss.get("/api/board").json()["lists"] for c in l["cards"] if c["source"])
    boss.put(f"/api/cards/{request_card['id']}/members", json={"usernames": ["staff"]})
    staff = make_client("staff", ["TODO:admin"], "管理部同仁")
    staff.post("/api/notifications/read", json={"all": True})
    fake_portal.items["REQ-2026-0001"]["status"] = "暫緩 / 不執行"
    runner.run_once()
    item = inbox(staff)["items"][0]
    assert (item["kind"], item["actorName"], item["read"]) == ("change", "系統（自動）", False)
    assert "暫緩 / 不執行" in item["message"]


def test_reading_and_marking_only_touch_my_own_notifications(boss, staff, viewer):
    card = new_card(boss)
    comment(boss, card["id"], f"{mention('管理部同仁', 'staff')} {mention('一般同仁', 'viewer')}")
    staff_note, viewer_note = inbox(staff)["items"][0], inbox(viewer)["items"][0]

    assert viewer.post("/api/notifications/read", json={"ids": [staff_note["id"]]}).json() == {"unread": 1}, "不能動別人的通知"
    assert inbox(staff)["unread"] == 1
    assert viewer.post("/api/notifications/read", json={"ids": [viewer_note["id"]]}).json() == {"unread": 0}
    assert inbox(viewer)["items"][0]["read"] is True and inbox(staff)["unread"] == 1

    assert boss.post("/api/notifications/read", json={}).status_code == 422
    assert boss.post("/api/notifications/read", json={"ids": [], "all": False}).status_code == 422
    assert boss.post("/api/notifications/read", json={"all": True, "extra": 1}).status_code == 422


def test_unread_count_rides_on_the_revision_poll(boss, staff, admin_db):
    from tests.conftest import revision

    card = new_card(boss)
    assert staff.get("/api/board/revision").json()["unread"] == 0
    comment(boss, card["id"], mention("管理部同仁", "staff"))
    assert staff.get("/api/board/revision").json()["unread"] == 1
    before = revision(admin_db)
    staff.post("/api/notifications/read", json={"all": True})
    assert staff.get("/api/board/revision").json()["unread"] == 0
    assert revision(admin_db) == before, "標成已讀是個人操作，不會讓所有人的畫面重新載入"


def test_notifications_never_reveal_cards_on_boards_the_person_cannot_see(boss, viewer):
    board_id = make_board(boss, "開會", visibility="admin")
    boss.post("/api/lists", json={"boardId": board_id, "title": "議程"})
    list_id = next(l["id"] for l in boss.get(f"/api/board?boardId={board_id}").json()["lists"])
    card = boss.post("/api/cards", json={"listId": list_id, "title": "機密議程"}).json()
    comment(boss, card["id"], mention("一般同仁", "viewer"))
    assert inbox(viewer) == {"items": [], "unread": 0, "avatars": {}}, "看板只有管理部看得到：同仁的通知不會露出那張卡片"
    assert viewer.get("/api/board/revision").json()["unread"] == 0

    boss.patch(f"/api/boards/{board_id}", json={"visibility": "all"})
    assert [i["cardTitle"] for i in inbox(viewer)["items"]] == ["機密議程"], "看板開放之後才看得到"
    boss.patch(f"/api/boards/{board_id}", json={"visibility": "admin"})
    assert inbox(viewer)["items"] == []


def test_deleting_a_card_removes_its_notifications(boss, staff, admin_db):
    card = new_card(boss)
    comment(boss, card["id"], mention("管理部同仁", "staff"))
    assert inbox(staff)["unread"] == 1
    boss.delete(f"/api/cards/{card['id']}")
    assert inbox(staff) == {"items": [], "unread": 0, "avatars": {}}
    cur = admin_db.cursor()
    cur.execute("SELECT count(*) FROM todo_test.notifications")
    assert cur.fetchone()[0] == 0


def test_notification_endpoints_need_a_todo_role(anonymous):
    assert anonymous.get("/api/notifications").status_code == 401
    assert anonymous.post("/api/notifications/read", json={"all": True}).status_code == 401
    nobody = make_client("nobody", [])
    assert nobody.get("/api/notifications").status_code == 403
    assert nobody.get("/api/avatar/boss").status_code == 403


# ── 大頭照 ──────────────────────────────────────────────────────────────

def test_avatars_ride_along_with_the_people_in_each_payload(boss, staff, viewer, fake_iam):
    fake_iam.avatars["sub-staff"] = (111, PNG)
    fake_iam.avatars["sub-viewer"] = (222, PNG + b"2")
    card = new_card(boss, "有頭像")
    boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff"]})
    top = comment(staff, card["id"], "我是同事")
    react(boss, top["id"], "👍")

    payload = viewer.get(f"/api/cards/{card['id']}").json()
    assert payload["avatars"] == {"staff": "111"}, "只帶這張卡片上出現的人；沒有頭像的人（boss）不在裡面"
    board = viewer.get("/api/board").json()
    assert board["avatars"] == {"staff": "111"}
    assert staff.get("/api/me").json()["avatars"] == {"staff": "111"}
    assert viewer.get("/api/me").json()["avatars"] == {"viewer": "222"}
    directory = {user["username"]: user["avatar"] for user in boss.get("/api/directory").json()["users"]}
    assert directory == {"boss": None, "staff": "111", "viewer": "222"}, "人員清單帶頭像版本，@提及與成員挑選用得到"
    assert "sub" not in str(boss.get("/api/directory").json()), "中央 IAM 的內部識別碼不外流"

    notified = comment(boss, card["id"], mention("管理部同仁", "staff"))
    assert notified["id"]
    assert inbox(staff)["avatars"] == {}, "通知裡的動作者（boss）沒有頭像"
    comment(staff, card["id"], mention("管理部主管", "boss"))
    assert inbox(boss)["avatars"] == {"staff": "111"}


def test_avatar_image_is_fetched_once_per_version_and_cached(viewer, boss, fake_iam):
    fake_iam.avatars["sub-staff"] = (111, PNG)
    first = viewer.get("/api/avatar/staff")
    assert first.status_code == 200 and first.content == PNG and first.headers["content-type"] == "image/png"
    assert "private" in first.headers["cache-control"] and "max-age" in first.headers["cache-control"]
    assert boss.get("/api/avatar/staff").content == PNG
    assert fake_iam.avatar_calls == 1, "同一個版本只向中央 IAM 取一次"

    fake_iam.avatars["sub-staff"] = (112, PNG + b"new")
    iam_directory.clear_cache()
    assert boss.get("/api/avatar/staff").content == PNG + b"new", "換了照片（版本變了）就重新取得"
    assert fake_iam.avatar_calls == 2


def test_missing_avatar_is_a_plain_404(boss, fake_iam):
    fake_iam.avatars["sub-staff"] = (111, PNG)
    assert boss.get("/api/avatar/boss").status_code == 404, "沒有頭像"
    assert boss.get("/api/avatar/nobody-here").status_code == 404, "沒有這個人"
    assert boss.get("/api/avatar/gone").status_code == 404, "已停用的帳號"
    assert boss.get("/api/avatar/STAFF").status_code == 200, "帳號不分大小寫"


def test_iam_being_down_only_costs_the_pictures(boss, staff, fake_iam):
    fake_iam.avatars["sub-staff"] = (111, PNG)
    card = new_card(boss)
    comment(staff, card["id"], "hello")
    fake_iam.fail = True
    iam_directory.clear_cache()
    payload = boss.get(f"/api/cards/{card['id']}").json()
    assert payload["comments"][0]["body"] == "hello" and payload["avatars"] == {}, "中央 IAM 掛了：看板照常運作，頭像退回姓名縮寫"
    assert boss.get("/api/board").status_code == 200 and boss.get("/api/me").status_code == 200
    assert boss.get("/api/avatar/staff").status_code == 404
    calls = fake_iam.calls
    for _ in range(3):
        boss.get(f"/api/cards/{card['id']}")
    assert fake_iam.calls == calls, "失敗後短時間內不再重試，不會每個請求都卡在逾時"


def test_non_image_avatar_responses_are_refused(boss, fake_iam, monkeypatch):
    fake_iam.avatars["sub-staff"] = (111, b"<html>not an image</html>")
    monkeypatch.setattr(iam_directory, "_AVATAR_TYPES", {"image/jpeg"})  # 假 IAM 回 image/png，這裡當成「類型不在白名單」
    assert boss.get("/api/avatar/staff").status_code == 404
