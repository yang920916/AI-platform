"""月度摘要（月報底稿）：數字由系統從歷史紀錄計算、存成快照、每月自動整理、匯出 Word、只有管理部看得到。

測的都是真正的函式與真正的資料庫。「一個月」以台灣時間切；有些測試用真的 API 操作一輪（發生在「現在」，所以是本月），
有些直接在歷史表寫入指定時間的紀錄，好精確測月初月底的邊界與「最後一次完成／取消」這類規則。
"""

import io
import json
import zipfile
from datetime import date, timedelta

import pytest

from backend import report_scheduler, reports
from backend.config import config
from backend.request_sync import runner
from tests.conftest import list_id, new_card, revision
from tests.test_history import insert_event, rows


def build_current():
    return reports.build_snapshot(reports.current_month())


def set_due(client, card_id, day: date):
    assert client.patch(f"/api/cards/{card_id}", json={"dueDate": day.isoformat()}).status_code == 200


# ── 用真的 API 操作一輪，核對每個數字 ─────────────────────────────────────

def test_a_month_of_real_operations(boss, staff, fake_iam, fake_portal, admin_db):
    today = reports.today()
    a, b, c = (new_card(boss, title) for title in ("A卡", "B卡", "C卡"))
    d, e = new_card(staff, "D卡"), new_card(staff, "E卡")
    f, g, h = (new_card(boss, title) for title in ("F卡", "G卡", "H卡"))
    assert boss.put(f"/api/cards/{a['id']}/members", json={"usernames": ["staff"]}).status_code == 200

    # 完成：A 完成；B 完成後取消；C 完成、取消、再完成；G 完成
    for card in (a, b, c, c, g):
        boss.patch(f"/api/cards/{card['id']}", json={"done": True})
    boss.patch(f"/api/cards/{b['id']}", json={"done": False})
    boss.patch(f"/api/cards/{c['id']}", json={"done": False})
    boss.patch(f"/api/cards/{c['id']}", json={"done": True})
    # 移動：A 一次；B 兩次（算一張）；C 只是在同一個列表換位置（不算）
    research, maintenance, development = list_id(admin_db, "研究"), list_id(admin_db, "維護"), list_id(admin_db, "開發")
    boss.post(f"/api/cards/{a['id']}/move", json={"listId": research, "index": 0})
    boss.post(f"/api/cards/{b['id']}/move", json={"listId": maintenance, "index": 0})
    boss.post(f"/api/cards/{b['id']}/move", json={"listId": research, "index": 0})
    boss.post(f"/api/cards/{c['id']}/move", json={"listId": development, "index": 0})
    # 待辦項目：A 完成 i1、i2 後取消 i2（算 1 項）；B 完成 j1（1 項）
    first = boss.post(f"/api/cards/{a['id']}/checklists", json={"title": "清單"}).json()["checklists"][0]["id"]
    items = [boss.post(f"/api/checklists/{first}/items", json={"text": text}).json()["itemId"] for text in ("i1", "i2", "i3")]
    boss.patch(f"/api/items/{items[0]}", json={"done": True})
    boss.patch(f"/api/items/{items[1]}", json={"done": True})
    boss.patch(f"/api/items/{items[1]}", json={"done": False})
    second = boss.post(f"/api/cards/{b['id']}/checklists", json={"title": "清單"}).json()["checklists"][0]["id"]
    j1 = boss.post(f"/api/checklists/{second}/items", json={"text": "j1"}).json()["itemId"]
    boss.patch(f"/api/items/{j1}", json={"done": True})
    # 留言：D 上三則（含一則回覆）；修改與刪除不算
    first_comment = boss.post(f"/api/cards/{d['id']}/comments", json={"body": "進度一"}).json()["comments"][0]["id"]
    staff.post(f"/api/cards/{d['id']}/comments", json={"body": "進度二"})
    boss.post(f"/api/cards/{d['id']}/comments", json={"body": "收到", "parentId": first_comment})
    boss.patch(f"/api/comments/{first_comment}", json={"body": "進度一（改）"})
    # 到期日：F 逾期 3 天沒完成；G 一樣逾期但已完成；H 下個月到期
    set_due(boss, f["id"], today - timedelta(days=3))
    set_due(boss, g["id"], today - timedelta(days=3))
    set_due(boss, h["id"], reports.next_month(today.replace(day=1)) + timedelta(days=14))
    # 需求提報：自動建立一張卡，之後狀態更新
    fake_portal.request()
    assert runner.run_once()["created"] == 1
    fake_portal.request(status="待排程")
    assert runner.run_once()["updated"] == 1

    snapshot = build_current()
    assert snapshot["totals"] == {"created": 9, "completed": 3, "moved": 2, "itemsDone": 2, "comments": 3}
    assert snapshot["month"] == reports.month_key(reports.current_month())
    assert snapshot["period"]["from"] == reports.current_month().isoformat()

    assert [board["title"] for board in snapshot["boards"]] == ["開發紀錄"]
    assert {key: snapshot["boards"][0][key] for key in ("created", "completed", "moved", "itemsDone", "comments")} == snapshot["totals"]

    completed = {card["title"]: card for card in snapshot["completedCards"]}
    assert set(completed) == {"A卡", "C卡", "G卡"}, "B 完成後取消不算；C 完成又取消又完成只算一次"
    assert completed["A卡"]["members"] == ["管理部同仁"] and completed["A卡"]["doneDate"] == today.isoformat() and completed["A卡"]["doneBy"] == "管理部主管"
    assert completed["A卡"]["exists"] is True and completed["A卡"]["boardId"] == 1

    created = {card["title"]: card for card in snapshot["createdCards"]}
    assert len(created) == 9 and created["出貨提醒自動化"]["system"] is True and created["出貨提醒自動化"]["by"] == "系統自動"
    assert created["D卡"]["by"] == "管理部同仁" and created["A卡"]["system"] is False

    progress = {card["title"]: card for card in snapshot["progressCards"]}
    assert set(progress) == {"B卡", "D卡", "出貨提醒自動化"}, "完成的 A、C、G 與沒有進展的卡片都不在裡面"
    assert (progress["B卡"]["moved"], progress["B卡"]["itemsDone"]) == (2, 1)
    assert progress["D卡"]["comments"] == 3 and progress["出貨提醒自動化"]["requestUpdates"] == 1

    assert [card["title"] for card in snapshot["overdueCards"]] == ["F卡"], "G 已完成不算逾期"
    assert snapshot["overdueCards"][0]["daysOverdue"] == 3 and snapshot["overdueCards"][0]["dueDate"] == (today - timedelta(days=3)).isoformat()
    assert [card["title"] for card in snapshot["upcomingCards"]] == ["H卡"]

    assert snapshot["requests"]["created"] == 1 and snapshot["requests"]["byStatus"] == {"待排程": 1}
    assert snapshot["requests"]["items"][0]["ref"] == "REQ-2026-0001" and snapshot["requests"]["items"][0]["exists"] is True

    members = {member["username"]: member for member in snapshot["members"]}
    assert set(members) == {"boss", "staff"}, "系統自動的紀錄不算在任何成員頭上"
    assert [member["name"] for member in snapshot["members"]] == sorted(member["name"] for member in snapshot["members"]), "依姓名排列，不排名"
    assert (members["boss"]["created"], members["staff"]["created"]) == (6, 2)
    assert (members["boss"]["completed"], members["boss"]["moved"], members["boss"]["itemsDone"]) == (3, 2, 2)
    assert (members["boss"]["comments"], members["staff"]["comments"]) == (2, 1)
    assert snapshot["truncated"] == {"completedCards": False, "createdCards": False, "progressCards": False, "requests": False}
    json.dumps(snapshot)  # 要能原封不動存成 JSON


def test_the_snapshot_does_not_change_when_cards_change_later(boss, admin_db):
    card = new_card(boss, "會被刪的卡")
    boss.patch(f"/api/cards/{card['id']}", json={"done": True})
    month = reports.current_month()
    reports.save_snapshot(month, reports.build_snapshot(month), "boss", overwrite=True)
    boss.patch(f"/api/cards/{card['id']}", json={"title": "改過名"})
    boss.delete(f"/api/cards/{card['id']}")

    saved = reports.load_snapshot(month)["data"]
    assert [(c["title"], c["exists"]) for c in saved["completedCards"]] == [("會被刪的卡", True)], "快照是整理當下的內容，之後怎麼改、刪都不變"
    refreshed = reports.build_snapshot(month)
    assert [(c["title"], c["exists"]) for c in refreshed["completedCards"]] == [("會被刪的卡", False)], "重新整理：卡片已不在，標題用完成當時歷史裡的名稱"
    assert refreshed["completedCards"][0]["members"] == [] and refreshed["completedCards"][0]["boardId"] is None


# ── 規則的邊界 ──────────────────────────────────────────────────────────

def test_the_month_is_cut_in_taiwan_time(admin_db):
    insert_event(admin_db, "2026-09-30T15:59:59+00:00", action="comment_added", card_id=1, card_title="X", summary="九月最後一秒")
    insert_event(admin_db, "2026-09-30T16:00:00+00:00", action="comment_added", card_id=1, card_title="X", summary="十月第一秒")
    insert_event(admin_db, "2026-10-31T15:59:59+00:00", action="comment_added", card_id=1, card_title="X", summary="十月最後一秒")
    insert_event(admin_db, "2026-10-31T16:00:00+00:00", action="comment_added", card_id=1, card_title="X", summary="十一月第一秒")
    comments = {month: reports.build_snapshot(date(2026, month, 1))["totals"]["comments"] for month in (9, 10, 11)}
    assert comments == {9: 1, 10: 2, 11: 1}


def test_completion_uses_the_last_done_or_undone_in_the_month(admin_db):
    def done(day, action, card, title, **extra):
        insert_event(admin_db, f"2026-{day}T02:00:00+00:00", action=action, card_id=card, card_title=title, entity_id=card, **extra)

    done("09-20", "card_done", 11, "九月就完成")
    done("09-30", "card_done", 12, "完成又取消")
    done("10-02", "card_undone", 12, "完成又取消")
    done("10-03", "card_done", 13, "十月完成")
    done("10-03", "card_done", 14, "完成又被刪")
    done("10-20", "card_deleted", 14, "完成又被刪")
    done("10-03", "card_done", 15, "完成取消再完成")
    done("10-04", "card_undone", 15, "完成取消再完成")
    done("10-05", "card_done", 15, "完成取消再完成")
    snapshot = reports.build_snapshot(date(2026, 10, 1))
    assert [card["title"] for card in snapshot["completedCards"]] == ["完成取消再完成", "完成又被刪", "十月完成"], "最近的在前；九月就完成的、完成又取消的不算；完成又被刪的仍算完成"
    assert snapshot["totals"]["completed"] == 3
    assert snapshot["completedCards"][0]["doneDate"] == "2026-10-05"


def test_completed_items_use_the_last_state_and_imported_rows_count_one_by_one(admin_db):
    def item(day, action, entity_id):
        insert_event(admin_db, f"2026-{day}T02:00:00+00:00", action=action, card_id=5, card_title="卡", entity_id=entity_id)

    item("10-03", "item_done", 21)
    item("10-04", "item_undone", 21)
    item("10-03", "item_done", 22)
    item("10-05", "item_done", 23)
    item("10-06", "item_undone", 23)
    item("10-07", "item_done", 23)
    item("10-08", "item_done", None)  # 上線時匯入的舊活動沒有項目編號：每筆各算一項
    item("10-08", "item_done", None)
    assert reports.build_snapshot(date(2026, 10, 1))["totals"]["itemsDone"] == 4


def test_progress_ignores_cards_that_were_finished_by_the_end_of_the_month(admin_db):
    insert_event(admin_db, "2026-09-25T02:00:00+00:00", action="card_done", card_id=31, card_title="九月已完成")
    insert_event(admin_db, "2026-10-10T02:00:00+00:00", action="comment_added", card_id=31, card_title="九月已完成")
    insert_event(admin_db, "2026-10-10T03:00:00+00:00", action="comment_added", card_id=32, card_title="十一月才完成")
    insert_event(admin_db, "2026-11-05T02:00:00+00:00", action="card_done", card_id=32, card_title="十一月才完成")
    insert_event(admin_db, "2026-10-10T04:00:00+00:00", action="comment_added", card_id=33, card_title="十月被刪")
    insert_event(admin_db, "2026-10-25T02:00:00+00:00", action="card_deleted", card_id=33, card_title="十月被刪")
    insert_event(admin_db, "2026-10-12T02:00:00+00:00", action="comment_added", card_id=34, card_title="一般進行中")
    insert_event(admin_db, "2026-10-12T03:00:00+00:00", action="card_created", card_id=35, card_title="只有新增沒進展")
    snapshot = reports.build_snapshot(date(2026, 10, 1))
    assert [card["title"] for card in snapshot["progressCards"]] == ["一般進行中", "十一月才完成"], "以月底的狀態為準：十一月才完成的，十月仍是進行中"
    assert snapshot["progressCards"][0]["lastDay"] == "2026-10-12" and snapshot["progressCards"][0]["exists"] is False
    assert [card["title"] for card in reports.build_snapshot(date(2026, 11, 1))["completedCards"]] == ["十一月才完成"]


def test_requests_of_deleted_cards_are_read_from_the_history(admin_db):
    insert_event(
        admin_db, "2026-10-05T02:00:00+00:00", actor="system", name="系統（自動）", source="system", action="source_created", card_id=41, card_title="出貨提醒",
        summary="系統自動從需求提報系統建立這張卡片（REQ-2026-0009 狀態為「待排程」）",
    )
    snapshot = reports.build_snapshot(date(2026, 10, 1))
    assert snapshot["requests"]["items"] == [{"ref": "REQ-2026-0009", "title": "出貨提醒", "status": "待排程", "cardId": 41, "boardId": None, "exists": False, "date": "2026-10-05"}]
    assert snapshot["requests"]["byStatus"] == {"待排程": 1}


def test_overdue_and_upcoming_are_relative_to_the_month_that_is_being_summarised(boss):
    this_month = reports.current_month()
    last_day_before = this_month - timedelta(days=1)
    late, late_done, on_first, later = (new_card(boss, title) for title in ("上月底到期", "上月底到期但完成", "本月一日到期", "下月到期"))
    set_due(boss, late["id"], last_day_before)
    set_due(boss, late_done["id"], last_day_before)
    boss.patch(f"/api/cards/{late_done['id']}", json={"done": True})
    set_due(boss, on_first["id"], this_month)
    set_due(boss, later["id"], reports.next_month(this_month) + timedelta(days=2))
    previous = reports.build_snapshot(reports.previous_month(this_month))
    assert [(c["title"], c["daysOverdue"]) for c in previous["overdueCards"]] == [("上月底到期", 1)], "整理上個月：到期日早於本月 1 日的才算逾期，本月 1 日到期的還不算"
    assert [c["title"] for c in previous["upcomingCards"]] == ["本月一日到期"], "上個月的「下月到期」就是本月到期的"


def test_history_that_starts_late_is_flagged(admin_db):
    insert_event(admin_db, "2026-10-20T02:00:00+00:00", action="card_created", card_id=1, card_title="X")
    assert reports.build_snapshot(date(2026, 10, 1))["partialHistory"] is True and reports.build_snapshot(date(2026, 10, 1))["historyFirstDay"] == "2026-10-20"
    assert reports.build_snapshot(date(2026, 11, 1))["partialHistory"] is False


# ── 快照的保存、每月自動整理、月份清單 ─────────────────────────────────────

def test_automatic_generation_only_creates_the_missing_previous_month(admin_db):
    previous = reports.previous_month(reports.current_month())
    assert reports.auto_generate_previous() is None, "上個月沒有歷史紀錄就不整理"
    insert_event(admin_db, f"{previous.isoformat()}T05:00:00+00:00", action="card_created", card_id=1, card_title="X")
    assert reports.auto_generate_previous() == reports.month_key(previous)
    snapshot = reports.load_snapshot(previous)
    assert snapshot["auto"] is True and snapshot["generatedBy"] == "system" and snapshot["refreshCount"] == 0 and snapshot["data"]["totals"]["created"] == 1

    insert_event(admin_db, f"{previous.isoformat()}T06:00:00+00:00", action="card_created", card_id=2, card_title="Y")
    assert reports.auto_generate_previous() is None, "已經有快照就不再整理，也不覆蓋"
    assert reports.load_snapshot(previous)["data"]["totals"]["created"] == 1

    assert reports.save_snapshot(previous, reports.build_snapshot(previous), "boss", overwrite=True) is True
    manual = reports.load_snapshot(previous)
    assert (manual["data"]["totals"]["created"], manual["generatedBy"], manual["auto"], manual["refreshCount"]) == (2, "boss", False, 1)
    assert reports.save_snapshot(previous, reports.build_snapshot(previous), "system", overwrite=False) is False, "自動整理不會蓋掉管理部整理過的"
    assert reports.load_snapshot(previous)["generatedBy"] == "boss"


def test_scheduler_runs_once_and_never_breaks_the_service(admin_db, monkeypatch):
    previous = reports.previous_month(reports.current_month())
    insert_event(admin_db, f"{previous.isoformat()}T05:00:00+00:00", action="card_created", card_id=1, card_title="X")
    assert report_scheduler.run_once() == {"ok": True, "generated": reports.month_key(previous)}
    assert report_scheduler.run_once() == {"ok": True, "generated": None}
    assert report_scheduler.status()["lastGenerated"] == reports.month_key(previous) and report_scheduler.status()["lastError"] is None

    monkeypatch.setattr(reports, "auto_generate_previous", lambda: 1 / 0)
    failed = report_scheduler.run_once()
    assert failed["ok"] is False and "ZeroDivision" not in failed["error"], "細節只記在 log，不外洩給畫面"
    assert report_scheduler.status()["lastError"]
    monkeypatch.undo()
    monkeypatch.setattr(config, "report_auto_enabled", False)
    assert report_scheduler.run_once()["skipped"] is True and "TODO_REPORT_AUTO_ENABLED" in report_scheduler.status()["disabledReason"]


def test_month_list_runs_from_the_first_history_month_to_now(admin_db):
    this_month = reports.current_month()
    two_months_ago = reports.previous_month(reports.previous_month(this_month))
    insert_event(admin_db, f"{two_months_ago.isoformat()}T05:00:00+00:00", action="card_created", card_id=1, card_title="X")
    reports.save_snapshot(reports.previous_month(this_month), reports.build_snapshot(reports.previous_month(this_month)), "boss", overwrite=True)
    months = reports.list_months()
    assert [m["month"] for m in months] == [reports.month_key(m) for m in (this_month, reports.previous_month(this_month), two_months_ago)]
    assert [(m["isCurrent"], m["hasSnapshot"]) for m in months] == [(True, False), (False, True), (False, False)]
    assert months[1]["generatedBy"] == "boss"


def test_months_helpers():
    assert reports.parse_month("2026-02") == date(2026, 2, 1)
    assert reports.next_month(date(2026, 12, 1)) == date(2027, 1, 1) and reports.previous_month(date(2027, 1, 1)) == date(2026, 12, 1)
    assert reports.previous_month(date(2026, 3, 1)) == date(2026, 2, 1)
    for bad in ("2026-13", "2026-00", "202611", "26-11", "1999-12", "2026-1", "", "2026-11-01"):
        with pytest.raises(Exception):
            reports.parse_month(bad)


def test_database_only_accepts_the_first_day_of_a_month(admin_db):
    import psycopg2

    cur = admin_db.cursor()
    with pytest.raises(psycopg2.errors.CheckViolation):
        cur.execute("INSERT INTO todo_test.monthly_snapshots (month, payload, generated_by) VALUES ('2026-10-15', '{}', 'x')")


# ── API 與權限 ──────────────────────────────────────────────────────────

def test_report_api_flow(boss, admin_db):
    card = new_card(boss, "這個月做的事")
    boss.patch(f"/api/cards/{card['id']}", json={"done": True})
    month = reports.month_key(reports.current_month())
    listing = boss.get("/api/reports/months").json()
    assert listing["months"][0] == {"month": month, "isCurrent": True, "hasSnapshot": False, "generatedAt": None, "generatedBy": None}
    assert listing["auto"]["enabled"] is True

    empty = boss.get(f"/api/reports/{month}").json()
    assert empty == {"month": month, "isCurrent": True, "snapshot": None}
    assert boss.get(f"/api/reports/{month}/export.docx").status_code == 409, "沒整理過不能匯出"

    history_before, board_revision = len(rows(admin_db)), revision(admin_db)
    made = boss.post(f"/api/reports/{month}/refresh").json()
    assert made["snapshot"]["generatedBy"] == "boss" and made["snapshot"]["auto"] is False and made["snapshot"]["refreshCount"] == 0
    assert made["snapshot"]["generatedByName"] == "管理部主管", "畫面顯示姓名，不是帳號"
    assert made["snapshot"]["data"]["totals"]["completed"] == 1
    assert len(rows(admin_db)) == history_before and revision(admin_db) == board_revision, "整理只動快照：不寫歷史、不改看板修訂號"
    again = boss.post(f"/api/reports/{month}/refresh").json()
    assert again["snapshot"]["refreshCount"] == 1
    assert boss.get(f"/api/reports/{month}").json()["snapshot"]["data"]["completedCards"][0]["title"] == "這個月做的事"
    assert boss.get("/api/reports/months").json()["months"][0]["hasSnapshot"] is True


def test_report_api_rejects_bad_months(boss):
    future = reports.month_key(reports.next_month(reports.current_month()))
    for month in ("2026-13", "abc", "2026-1", future):
        assert boss.get(f"/api/reports/{month}").status_code == 422, month
        assert boss.post(f"/api/reports/{month}/refresh").status_code == 422, month
        assert boss.get(f"/api/reports/{month}/export.docx").status_code == 422, month


@pytest.mark.parametrize("path", ["/api/reports/months", "/api/reports/2026-10"])
def test_reports_are_for_the_management_department_only(path, boss, viewer, anonymous):
    assert boss.get(path).status_code == 200
    assert viewer.get(path).status_code == 403 and anonymous.get(path).status_code == 401
    for client, status in ((viewer, 403), (anonymous, 401)):
        assert client.post("/api/reports/2026-10/refresh").status_code == status
        assert client.get("/api/reports/2026-10/export.docx").status_code == status


def test_reports_page_is_for_admins_only(boss, viewer, anonymous):
    from backend.auth_routes import safe_next

    assert boss.get("/reports").status_code == 200
    denied = viewer.get("/reports")
    assert denied.status_code == 403 and "管理部" in denied.text
    redirect = anonymous.get("/reports", follow_redirects=False)
    assert redirect.status_code == 303 and redirect.headers["location"] == "/login?next=%2Freports"
    assert safe_next("/reports") == "/reports" and safe_next("/reports?month=2026-10") == "/reports?month=2026-10"
    for bad in ("/reportsx", "//reports", "/reports\\x"):
        assert safe_next(bad) == "/", bad


# ── Word 底稿 ───────────────────────────────────────────────────────────

def test_word_draft_has_the_numbers_and_lists(boss, staff, fake_iam, admin_db):
    docx = pytest.importorskip("docx")
    today = reports.today()
    done = new_card(boss, "完成的甲案")
    boss.put(f"/api/cards/{done['id']}/members", json={"usernames": ["staff"]})
    boss.patch(f"/api/cards/{done['id']}", json={"done": True})
    working = new_card(boss, "進行中的乙案")
    staff.post(f"/api/cards/{working['id']}/comments", json={"body": "做到一半"})
    late = new_card(boss, "逾期的丙案")
    set_due(boss, late["id"], today - timedelta(days=2))
    month = reports.month_key(reports.current_month())
    boss.post(f"/api/reports/{month}/refresh")

    response = boss.get(f"/api/reports/{month}/export.docx")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert response.headers["content-disposition"] == f'attachment; filename="todo-report-{month}.docx"'
    assert zipfile.is_zipfile(io.BytesIO(response.content))
    text = "\n".join(paragraph.text for paragraph in docx.Document(io.BytesIO(response.content)).paragraphs)
    year, number = month.split("-")
    assert f"管理部月報（{year} 年 {int(number)} 月）" in text
    for expected in ("一、本月重點成果", "二、各看板進度", "三、需求處理情形", "四、遇到的問題與延誤", "五、下月預計工作", "附：本月新增的卡片"):
        assert expected in text
    assert "本月新增卡片 3 張、完成卡片 1 張" in text and "留言 1 則" in text
    assert "完成的甲案" in text and "負責：管理部同仁" in text
    assert "進行中：進行中的乙案" in text and "逾期的丙案" in text and "已逾期 2 天" in text
    assert "（請補充下月預計工作。）" in text
    assert "排名" not in text, "月報底稿不做個人排名"


def test_word_draft_uses_the_saved_snapshot_not_a_fresh_count(boss):
    pytest.importorskip("docx")
    month = reports.month_key(reports.current_month())
    new_card(boss, "整理時就有的卡")
    boss.post(f"/api/reports/{month}/refresh")
    new_card(boss, "整理之後才新增的卡")
    import docx

    text = "\n".join(p.text for p in docx.Document(io.BytesIO(boss.get(f"/api/reports/{month}/export.docx").content)).paragraphs)
    assert "整理時就有的卡" in text and "整理之後才新增的卡" not in text, "月報的依據不會在匯出時悄悄變掉"


def test_word_export_reports_a_missing_library_instead_of_crashing(boss, monkeypatch):
    import builtins

    month = reports.month_key(reports.current_month())
    boss.post(f"/api/reports/{month}/refresh")
    real_import = builtins.__import__

    def refuse_docx(name, *args, **kwargs):
        if name == "docx" or name.startswith("docx."):
            raise ImportError("no docx")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", refuse_docx)
    response = boss.get(f"/api/reports/{month}/export.docx")
    assert response.status_code == 503 and "python-docx" in response.json()["detail"]
