"""需求提報同步：需求被標成「待排程」或「已列入排程」後，看板自己在「需求提報系統」列表長出卡片。

這裡用假的需求提報系統（真的走 HTTP）測同步規則；跟真實的需求提報系統程式是否對得上，
由 test_portal_contract.py 負責。
"""

import pytest

from backend.config import config
from backend.request_sync import runner
from tests.conftest import SYNC_KEY, new_card, revision

REF = "REQ-2026-0001"


def sync():
    return runner.run_once()


def request_list(client):
    board = client.get("/api/board").json()
    return next(item for item in board["lists"] if item["systemKey"] == "request-portal")


def source_card(client, ref=REF):
    card = next((c for item in client.get("/api/board").json()["lists"] for c in item["cards"] if c["source"] and c["source"]["ref"] == ref), None)
    return client.get(f"/api/cards/{card['id']}").json() if card else None


def test_disabled_without_key_does_nothing(boss, fake_portal, monkeypatch):
    monkeypatch.setattr(config, "request_sync_key", "")
    fake_portal.request()
    result = sync()
    assert result["skipped"] is True and "TODO_REQUEST_SYNC_KEY" in result["error"]
    assert request_list(boss)["cards"] == []
    assert fake_portal.requests == []
    status = runner.status()
    assert status["enabled"] is False and "TODO_REQUEST_SYNC_KEY" in status["disabledReason"]


def test_disabled_by_switch(boss, fake_portal, monkeypatch):
    monkeypatch.setattr(config, "request_sync_enabled", False)
    fake_portal.request()
    assert sync()["skipped"] is True and request_list(boss)["cards"] == []


def test_scheduled_request_becomes_a_card_in_the_request_list(boss, fake_portal):
    fake_portal.request()
    result = sync()
    assert result == {"ok": True, "created": 1, "updated": 0, "cleared": 0}
    cards = request_list(boss)["cards"]
    assert [c["title"] for c in cards] == ["出貨提醒自動化"]
    assert cards[0]["source"] == {"kind": "request", "ref": REF, "status": "已列入排程", "priority": "高"}

    card = source_card(boss)
    data = card["source"]["data"]
    assert card["listTitle"] == "需求提報系統" and card["description"] == "" and card["createdBy"] == "system"
    assert (data["requestNo"], data["requester"], data["department"], data["scheduledAt"]) == (REF, "王小明", "業務部", "2026-10-05T03:00:00+00:00")
    assert [f["label"] for f in data["fields"]] == ["使用部門", "遇到的問題", "預期成果"]
    assert [(m["role"], m["body"], m["createdAt"]) for m in data["messages"]] == [
        ("admin", "請補充 ERP 匯出的欄位", "2026-10-02T01:00:00+00:00"),
        ("user", "附上範例檔", "2026-10-03T01:00:00+00:00"),
    ]
    assert data["messages"][1]["attachments"] == [{"id": 12, "name": "orders-sample.xlsx", "size": 11, "createdAt": "2026-10-03T01:00:00+00:00"}]
    assert [a["name"] for a in data["attachments"]] == ["流程圖.pdf"]
    # 每個自動修改都看得到：活動紀錄寫明是系統做的
    activity = card["activities"][0]
    assert activity["actorUsername"] == "system" and activity["kind"] == "source_created"
    assert activity["message"] == f"系統自動從需求提報系統建立這張卡片（{REF} 狀態為「已列入排程」）"


def test_requests_not_waiting_for_a_schedule_are_ignored(boss, fake_portal):
    for number, status in (("0002", "評估中"), ("0003", "待補資料"), ("0004", "已送出"), ("0005", "暫緩 / 不執行")):
        fake_portal.request(f"REQ-2026-{number}", status=status)
    assert sync()["created"] == 0
    assert request_list(boss)["cards"] == []


def test_a_request_waiting_for_a_schedule_gets_a_card_and_scheduling_it_only_updates_that_card(boss, fake_portal):
    item = fake_portal.request(status="待排程", scheduledAt=None)
    assert sync()["created"] == 1
    card = source_card(boss)
    assert card["source"]["status"] == "待排程" and card["source"]["data"]["scheduledAt"] is None
    assert card["activities"][0]["message"] == f"系統自動從需求提報系統建立這張卡片（{REF} 狀態為「待排程」）"
    item["status"] = "已列入排程"
    result = sync()
    assert result["created"] == 0 and result["updated"] == 1, "從待排程變成已列入排程只更新同一張卡片，不會再長一張"
    after = source_card(boss)
    assert after["id"] == card["id"] and after["source"]["status"] == "已列入排程"
    assert after["activities"][0]["message"] == "系統自動更新需求資訊：需求處理狀態由「待排程」變為「已列入排程」"
    assert len(request_list(boss)["cards"]) == 1


def test_dismissed_pending_card_stays_deleted_while_it_is_still_waiting(boss, fake_portal):
    item = fake_portal.request(status="待排程")
    sync()
    boss.delete(f"/api/cards/{source_card(boss)['id']}")
    item["status"] = "已列入排程"
    assert sync()["created"] == 0, "待排程→已列入排程不算「離開」，管理部刪掉的卡片不會被長回來"
    item["status"] = "評估中"
    assert sync()["cleared"] == 1


def test_unchanged_request_changes_nothing_and_keeps_the_revision(boss, fake_portal, admin_db):
    fake_portal.request()
    sync()
    before, card_before = revision(admin_db), source_card(boss)
    result = sync()
    assert result == {"ok": True, "created": 0, "updated": 0, "cleared": 0}
    assert revision(admin_db) == before, "沒有任何變動就不該讓所有人的畫面重新載入"
    assert source_card(boss)["activities"] == card_before["activities"]


def test_second_sync_asks_for_the_requests_it_already_knows(boss, fake_portal):
    fake_portal.request()
    sync()
    sync()
    assert fake_portal.requests[0]["include"] == []
    assert fake_portal.requests[1]["include"] == [REF], "已有的卡片要一併問，需求離開排程時才知道"


def test_new_reply_and_attachment_update_the_snapshot_with_a_visible_log(boss, fake_portal):
    item = fake_portal.request()
    sync()
    item["messages"].append(
        {"id": 3, "role": "admin", "author": "管理部", "body": "已排在十一月", "createdAt": "2026-10-09T01:00:00+00:00",
         "attachments": [{"id": 13, "name": "排程.png", "size": 5, "createdAt": "2026-10-09T01:00:00+00:00"}]}
    )
    result = sync()
    assert result["updated"] == 1
    card = source_card(boss)
    assert len(card["source"]["data"]["messages"]) == 3
    assert card["activities"][0]["message"] == "系統自動更新需求資訊：新增 1 則往來回覆、新增 1 個附件"
    assert card["activities"][0]["actorName"] == "系統（自動）"


def test_sync_never_overwrites_what_admins_wrote_on_the_card(boss, fake_portal, fake_iam):
    item = fake_portal.request()
    sync()
    card = source_card(boss)
    boss.patch(f"/api/cards/{card['id']}", json={"title": "出貨提醒（改名）", "description": "我們自己的筆記", "dueDate": "2026-12-01"})
    checklist = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "開發項目"}).json()["checklists"][0]
    boss.post(f"/api/checklists/{checklist['id']}/items", json={"text": "寫 API"})
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": "進度 30%"})
    boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff"]})
    item["title"] = "需求端改了標題"
    item["fields"].append({"label": "發生頻率", "value": "每天"})
    sync()
    after = source_card(boss)
    assert after["title"] == "出貨提醒（改名）" and after["description"] == "我們自己的筆記" and after["dueDate"] == "2026-12-01"
    assert [i["text"] for i in after["checklists"][0]["items"]] == ["寫 API"]
    assert [c["body"] for c in after["comments"]] == ["進度 30%"] and [m["username"] for m in after["members"]] == ["staff"]
    assert after["source"]["data"]["title"] == "需求端改了標題"
    assert "提報內容有更新" in after["activities"][0]["message"]


def test_moved_card_stays_where_admins_put_it(boss, fake_portal):
    item = fake_portal.request()
    sync()
    card = source_card(boss)
    develop = next(l["id"] for l in boss.get("/api/board").json()["lists"] if l["title"] == "開發")
    boss.post(f"/api/cards/{card['id']}/move", json={"listId": develop, "index": 0})
    item["messages"].append({"id": 9, "role": "user", "author": "王小明", "body": "再問一下", "createdAt": "2026-10-10T01:00:00+00:00", "attachments": []})
    sync()
    assert source_card(boss)["listTitle"] == "開發"
    assert request_list(boss)["cards"] == [], "同步不會把管理部搬走的卡片搬回來，也不會另外再建一張"


def test_request_leaving_the_schedule_updates_the_card_but_never_deletes_it(boss, fake_portal):
    item = fake_portal.request()
    sync()
    card = source_card(boss)
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": "已經開工"})
    item["status"] = "暫緩 / 不執行"
    result = sync()
    assert result["updated"] == 1
    after = source_card(boss)
    assert after["source"]["status"] == "暫緩 / 不執行"
    assert after["activities"][0]["message"] == "系統自動更新需求資訊：需求處理狀態由「已列入排程」變為「暫緩 / 不執行」"
    assert after["comments"][0]["body"] == "已經開工"
    on_board = request_list(boss)["cards"][0]["source"]
    assert on_board["status"] == "暫緩 / 不執行", "看板上就看得出這張卡片的需求已經不在排程"


def test_deleting_an_auto_card_keeps_it_deleted_until_the_request_is_rescheduled(boss, fake_portal, admin_db):
    item = fake_portal.request()
    sync()
    card = source_card(boss)
    boss.delete(f"/api/cards/{card['id']}")
    assert sync()["created"] == 0 and request_list(boss)["cards"] == [], "管理部刪掉的卡片不會被長回來"
    assert fake_portal.requests[-1]["include"] == [REF]

    item["status"] = "評估中"
    assert sync()["cleared"] == 1, "需求離開排程，就清掉「刪過」的記錄"
    assert request_list(boss)["cards"] == []
    item["status"] = "已列入排程"
    assert sync()["created"] == 1, "之後再次列入排程會重新建立卡片"
    assert [c["source"]["ref"] for c in request_list(boss)["cards"]] == [REF]


def test_two_requests_make_two_cards_in_order(boss, fake_portal):
    fake_portal.request("REQ-2026-0001", title="第一個")
    fake_portal.request("REQ-2026-0002", title="第二個")
    assert sync()["created"] == 2
    assert [c["title"] for c in request_list(boss)["cards"]] == ["第一個", "第二個"]
    fake_portal.request("REQ-2026-0003", title="第三個")
    sync()
    assert [c["title"] for c in request_list(boss)["cards"]] == ["第一個", "第二個", "第三個"]


@pytest.mark.parametrize("fail_status,expected", [(401, "TODO_REQUEST_SYNC_KEY 不一致"), (404, "沒有開放內部 API"), (500, "HTTP 500")])
def test_portal_errors_are_reported_and_the_board_keeps_working(boss, fake_portal, fail_status, expected):
    fake_portal.request()
    fake_portal.fail_status = fail_status
    result = sync()
    assert result["ok"] is False and expected in result["error"]
    assert expected in runner.status()["lastError"]
    assert request_list(boss)["cards"] == []
    assert new_card(boss, "照常使用")["title"] == "照常使用"
    fake_portal.fail_status = None
    assert sync()["created"] == 1
    assert runner.status()["lastError"] is None and runner.status()["lastOkAt"]


def test_portal_unreachable(boss, fake_portal, monkeypatch):
    monkeypatch.setattr(config, "request_sync_url", "http://127.0.0.1:9")
    result = sync()
    assert result["ok"] is False and "無法連線到需求提報系統" in result["error"]
    assert boss.get("/api/board").status_code == 200


def test_wrong_key_is_rejected_by_the_portal(boss, fake_portal, monkeypatch):
    monkeypatch.setattr(config, "request_sync_key", "not-the-key")
    fake_portal.request()
    assert "不一致" in sync()["error"]


def test_malformed_items_are_skipped_not_fatal(boss, fake_portal):
    good = fake_portal.request()
    fake_portal.items["bad1"] = {"title": "沒有編號", "status": "已列入排程"}
    fake_portal.items["bad2"] = {"requestNo": "REQ-2026-0009", "title": 5, "status": "已列入排程", "fields": "oops", "messages": [None, {"id": "x"}], "attachments": 3}
    result = sync()
    assert result["ok"] is True and result["created"] == 2
    odd = source_card(boss, "REQ-2026-0009")
    assert odd["title"] == "REQ-2026-0009" and odd["source"]["data"]["messages"] == []
    assert source_card(boss, good["requestNo"]) is not None


def test_long_text_is_truncated(boss, fake_portal):
    fake_portal.request(fields=[{"label": "使用部門", "value": "字" * 50000}], title="標" * 500)
    sync()
    data = source_card(boss)["source"]["data"]
    assert len(data["fields"][0]["value"]) == 10000 and len(data["title"]) == 200


def test_failed_sync_leaves_no_partial_cards(boss, fake_portal, monkeypatch):
    fake_portal.request("REQ-2026-0001")
    fake_portal.request("REQ-2026-0002")
    calls = {"n": 0}
    original = runner.log_activity

    def explode(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("資料庫在第二張卡片時出問題")
        return original(*args, **kwargs)

    monkeypatch.setattr(runner, "log_activity", explode)
    result = sync()
    assert result["ok"] is False and "未預期" in result["error"]
    assert request_list(boss)["cards"] == [], "整輪同步是一個交易：失敗就整批回復"
    monkeypatch.setattr(runner, "log_activity", original)
    assert sync()["created"] == 2


# ── 誰看得到需求內容 ────────────────────────────────────────────────────

def test_viewers_see_status_but_not_request_contents_by_default(boss, viewer, fake_portal):
    fake_portal.request()
    sync()
    admin_view, user_view = source_card(boss), source_card(viewer)
    assert admin_view["source"]["detailsVisible"] is True and admin_view["source"]["data"]["messages"]
    assert user_view["source"]["detailsVisible"] is False and "data" not in user_view["source"]
    assert (user_view["source"]["ref"], user_view["source"]["status"], user_view["source"]["priority"]) == (REF, "已列入排程", "高")
    flat = str(user_view)
    for secret in ("王小明", "容易忘記追蹤訂單", "請補充 ERP", "orders-sample"):
        assert secret not in flat, secret
    # 管理部自己在卡片上寫的內容，所有人都看得到
    boss.post(f"/api/cards/{admin_view['id']}/comments", json={"body": "預計 11 月底上線"})
    assert source_card(viewer)["comments"][0]["body"] == "預計 11 月底上線"


def test_flag_opens_request_contents_to_viewers(viewer, fake_portal, monkeypatch):
    fake_portal.request()
    sync()
    monkeypatch.setattr(config, "user_sees_request_details", True)
    view = source_card(viewer)
    assert view["source"]["detailsVisible"] is True and view["source"]["data"]["requester"] == "王小明"


# ── 需求提報系統的附件（由本系統代為下載） ───────────────────────────────

def test_admin_downloads_request_attachments_through_the_board(boss, fake_portal):
    fake_portal.request()
    sync()
    card = source_card(boss)
    pdf = boss.get(f"/api/cards/{card['id']}/source-attachments/11")
    assert pdf.status_code == 200 and pdf.content == b"%PDF-1.4 x"
    assert pdf.headers["content-type"] == "application/pdf" and pdf.headers["content-disposition"].startswith("inline;")
    reply_file = boss.get(f"/api/cards/{card['id']}/source-attachments/12")
    assert reply_file.content == b"xlsx-bytes!"
    assert reply_file.headers["content-disposition"].startswith("attachment;") and reply_file.headers["content-type"] == "application/octet-stream"
    assert "orders-sample.xlsx" in reply_file.headers["content-disposition"]


def test_only_attachments_listed_on_that_card_can_be_fetched(boss, fake_portal):
    fake_portal.request()
    fake_portal.files[99] = "別張需求的附件".encode()
    sync()
    card = source_card(boss)
    assert boss.get(f"/api/cards/{card['id']}/source-attachments/99").status_code == 404
    manual = new_card(boss, "手動卡片")
    assert boss.get(f"/api/cards/{manual['id']}/source-attachments/11").status_code == 404
    assert boss.get("/api/cards/999999/source-attachments/11").status_code == 404


def test_viewer_cannot_fetch_request_attachments_unless_allowed(boss, viewer, fake_portal, monkeypatch):
    fake_portal.request()
    sync()
    card = source_card(boss)
    assert viewer.get(f"/api/cards/{card['id']}/source-attachments/11").status_code == 403
    monkeypatch.setattr(config, "user_sees_request_details", True)
    assert viewer.get(f"/api/cards/{card['id']}/source-attachments/11").status_code == 200


def test_attachment_download_reports_portal_trouble_without_breaking(boss, fake_portal):
    fake_portal.request()
    sync()
    card = source_card(boss)
    fake_portal.fail_status = 500
    response = boss.get(f"/api/cards/{card['id']}/source-attachments/11")
    assert response.status_code == 503 and "需求提報系統" in response.json()["detail"]
    fake_portal.fail_status = None
    del fake_portal.files[11]
    assert boss.get(f"/api/cards/{card['id']}/source-attachments/11").status_code == 503


# ── 畫面上的同步操作 ────────────────────────────────────────────────────

def test_sync_endpoints(boss, viewer, fake_portal):
    fake_portal.request()
    assert viewer.post("/api/sync/run").status_code == 403 and viewer.get("/api/sync/status").status_code == 403
    before = boss.get("/api/sync/status").json()
    assert before["enabled"] is True and before["lastRunAt"] is None and before["intervalSeconds"] == config.request_sync_interval_seconds
    ran = boss.post("/api/sync/run").json()
    assert ran["result"]["created"] == 1 and ran["status"]["lastOkAt"] and ran["status"]["lastError"] is None
    assert ran["status"]["lastSummary"] == {"created": 1, "updated": 0, "cleared": 0}
    assert boss.get("/api/me").json()["requestSyncEnabled"] is True


def test_concurrent_run_is_refused_instead_of_doubled(boss, fake_portal):
    fake_portal.request()
    assert runner._run_lock.acquire(blocking=False)
    try:
        assert sync() == {"ok": False, "skipped": True, "error": "同步正在進行中"}
    finally:
        runner._run_lock.release()


def test_placeholder_or_short_keys_count_as_not_configured():
    from backend.config import usable_key

    assert usable_key("  " + SYNC_KEY + "  ") == SYNC_KEY
    for bad in ("", "   ", "short", "replace-with-a-long-random-value", "Replace-With-Something-Long-Enough"):
        assert usable_key(bad) == "", bad
