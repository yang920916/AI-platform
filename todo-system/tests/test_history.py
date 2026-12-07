"""歷史紀錄：每個操作在同一個交易裡留下永久紀錄；卡片刪除、改名都不影響；資料庫層只增不改；只有管理部看得到。

測的都是真正的函式與真正的資料庫（用真的 migration 與最小權限帳號建出來的結構）。
"""

import csv
import io
import json

import psycopg2
import pytest

from backend import history, history_queries
from backend.request_sync import runner
from backend.tx import SYSTEM_ACTOR, write_tx
from tests.conftest import SYSTEM_DIR, TEST_PASSWORD, TEST_ROLE, TEST_SCHEMA, admin_connect_kwargs, default_board_id, list_id, make_board, new_card
from tests.test_access import PERSONAL_ROUTES, WRITE_METHODS, api_routes
from tests.test_attachments import upload

COLUMNS = (
    "id, occurred_at, actor_username, actor_name, source, imported, action, entity, entity_id, entity_label, "
    "board_id, board_title, list_id, list_title, card_id, card_title, summary, changes"
)


def rows(admin_db, where="TRUE", params=()):
    cur = admin_db.cursor()
    cur.execute(f"SELECT {COLUMNS} FROM {TEST_SCHEMA}.history_events WHERE {where} ORDER BY id", params)
    names = [column.name for column in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]


def actions(admin_db, where="TRUE", params=()):
    return [row["action"] for row in rows(admin_db, where, params)]


def insert_event(admin_db, at, actor="boss", name="管理部主管", action="card_created", summary="新增了卡片", **extra):
    values = {
        "occurred_at": at, "actor_username": actor, "actor_name": name, "source": "manual", "action": action,
        "entity": history.ACTIONS[action][0], "summary": summary, "board_id": 1, "board_title": "開發紀錄",
        "list_title": "", "card_title": "", "changes": "[]",
    }
    values.update(extra)
    cur = admin_db.cursor()
    cur.execute(
        f"INSERT INTO {TEST_SCHEMA}.history_events ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))})",
        list(values.values()),
    )


# ── 沒有漏記的操作 ──────────────────────────────────────────────────────

# 這兩份清單是刻意的：之後新增的寫入 API 如果兩邊都沒列，test_every_write_route_is_accounted_for 會失敗，
# 逼著開發的人決定「這個操作要不要進歷史」，不會悄悄漏記。
RECORDED_ROUTES = {
    ("POST", "/api/boards"), ("PATCH", "/api/boards/{board_id}"), ("DELETE", "/api/boards/{board_id}"), ("POST", "/api/boards/{board_id}/move"),
    ("POST", "/api/lists"), ("PATCH", "/api/lists/{list_id}"), ("DELETE", "/api/lists/{list_id}"), ("POST", "/api/lists/{list_id}/move"),
    ("POST", "/api/cards"), ("PATCH", "/api/cards/{card_id}"), ("DELETE", "/api/cards/{card_id}"), ("POST", "/api/cards/{card_id}/move"),
    ("POST", "/api/cards/{card_id}/attachments"), ("DELETE", "/api/attachments/{attachment_id}"),
    ("POST", "/api/cards/{card_id}/dates"), ("PATCH", "/api/dates/{date_id}"), ("DELETE", "/api/dates/{date_id}"),
    ("POST", "/api/cards/{card_id}/checklists"), ("PATCH", "/api/checklists/{checklist_id}"), ("DELETE", "/api/checklists/{checklist_id}"),
    ("POST", "/api/checklists/{checklist_id}/items"), ("PATCH", "/api/items/{item_id}"), ("DELETE", "/api/items/{item_id}"),
    ("POST", "/api/items/{item_id}/move"), ("POST", "/api/cards/{card_id}/plan-sync"),
    ("POST", "/api/cards/{card_id}/comments"), ("PATCH", "/api/comments/{comment_id}"), ("DELETE", "/api/comments/{comment_id}"),
    ("POST", "/api/labels"), ("PATCH", "/api/labels/{label_id}"), ("DELETE", "/api/labels/{label_id}"),
    ("PUT", "/api/cards/{card_id}/labels"), ("PUT", "/api/cards/{card_id}/members"),
}
NOT_RECORDED = PERSONAL_ROUTES | {
    ("PUT", "/api/comments/{comment_id}/reactions"),  # 表情不記錄（只影響通知與留言的小標記）
    ("POST", "/api/sync/run"),  # 同步本身有改到看板時，由 log_activity 記成「系統自動」
    ("POST", "/api/sync/calendar/run"),  # 行事曆對帳不改看板資料
    ("POST", "/api/reports/{month}/refresh"),  # 整理月度摘要只動快照：不改看板、不寫歷史
    ("POST", "/api/reports/llm/test"),  # 測試連線：只叫一次模型，不寫任何資料
    ("PUT", "/api/reports/settings"),  # 月報寫法設定：不是看板資料
    ("POST", "/api/reports/{month}/draft/generate"),  # 產生草稿只寫草稿與工作紀錄，不動看板
    ("POST", "/api/reports/{month}/drafts"),  # 存草稿的新版本
    ("DELETE", "/api/reports/{month}/drafts/{version}"),  # 刪掉一版底稿（軟刪除，只動月報自己的資料）
    ("POST", "/api/reports/{month}/finals"),  # 繳交最終版：只存進月報的繳交區，不動看板
    ("POST", "/api/reports/{month}/finals/{version}/learn"),  # 讓系統學習這份最終版：只寫知識條目與學習紀錄
    ("DELETE", "/api/reports/{month}/finals/{version}"),  # 撤回一筆繳交（只標記）
    ("PUT", "/api/learning/settings"),  # 學習設定（開關、時間、排除的看板）：不是看板資料
    ("POST", "/api/learning/run"),  # 初次學習／立即學習：只寫知識條目與學習紀錄，不動看板
    ("POST", "/api/learning/entries/{entry_id}/state"),  # 重新啟用／停用一條知識（有自己的學習紀錄）
    ("POST", "/api/learning/rag/push"),  # 重新推送到 RAG
    ("POST", "/api/learning/rag/test"),  # 測試 RAG 連線：只問狀態，不寫任何資料
    ("POST", "/api/systems/sync"),  # 重新讀取中央 IAM 的系統清單：只動系統板自己的主卡
    ("PUT", "/api/systems/{client_id}/aliases"),  # 系統板的別名：有自己的紀錄（system_events），不是看板資料
    ("POST", "/api/systems/planned"),  # 建立規劃中的系統（系統板 V3）：有自己的紀錄（system_events），不是看板資料
    ("POST", "/api/systems/{client_id}/link"),  # 規劃中的系統對應到正式系統：同上
    ("DELETE", "/api/systems/{client_id}"),  # 刪除規劃中的系統：同上
    ("POST", "/api/checklists/{checklist_id}/move"),  # 待辦清單換順序：只改排列，不改名稱、項目與勾選；跟待辦項目在同一份清單內換順序一樣不記歷史
}


def test_every_write_route_is_accounted_for():
    writes = {(method, path) for method, path in api_routes() if method in WRITE_METHODS}
    assert writes - NOT_RECORDED == RECORDED_ROUTES, "有寫入 API 沒有決定要不要進歷史（見 RECORDED_ROUTES／NOT_RECORDED）"
    assert not [route for route in api_routes() if route[1].startswith("/api/history") and route[0] != "GET"], "歷史只能讀，不能有任何寫入路由"


def test_every_action_is_produced_by_a_real_operation(boss, staff, fake_iam, fake_portal, admin_db):
    """從頭到尾用真的 API 操作一輪；歷史裡出現的操作類型必須剛好等於 history.ACTIONS 的全部
    （沒有哪個類型漏記，也沒有永遠不會出現的死項目）。"""
    # 看板與列表
    board = make_board(boss, "開會")
    assert boss.patch(f"/api/boards/{board}", json={"title": "週會"}).status_code == 200
    assert boss.patch(f"/api/boards/{board}", json={"visibility": "all"}).status_code == 200
    spare = make_board(boss, "備用")
    assert boss.post(f"/api/boards/{spare}/move", json={"index": 0}).status_code == 200
    for title in ("待討論", "已討論"):
        assert boss.post("/api/lists", json={"boardId": board, "title": title}).status_code == 201
    first, second = [item["id"] for item in boss.get(f"/api/board?boardId={board}").json()["lists"]]
    assert boss.patch(f"/api/lists/{first}", json={"title": "待決議"}).status_code == 200
    assert boss.post(f"/api/lists/{second}/move", json={"index": 0}).status_code == 200
    assert boss.delete(f"/api/lists/{first}").status_code == 200
    assert boss.delete(f"/api/boards/{spare}").status_code == 200

    # 卡片
    card_id = new_card(boss, "報價")["id"]
    assert boss.patch(f"/api/cards/{card_id}", json={"title": "報價單", "description": "先寫初稿", "dueDate": "2026-12-01"}).status_code == 200
    assert boss.patch(f"/api/cards/{card_id}", json={"done": True}).status_code == 200
    assert boss.patch(f"/api/cards/{card_id}", json={"done": False}).status_code == 200
    # 其他日期（V6 卡片日期）：新增、修改、勾選已達成、取消勾選、刪除
    made = boss.post(f"/api/cards/{card_id}/dates", json={"kind": "milestone", "date": "2026-11-20", "note": "初稿"})
    assert made.status_code == 201, made.text
    date_id = made.json()["dates"][0]["id"]
    assert boss.patch(f"/api/dates/{date_id}", json={"date": "2026-11-25"}).status_code == 200
    assert boss.patch(f"/api/dates/{date_id}", json={"achieved": True}).status_code == 200
    assert boss.patch(f"/api/dates/{date_id}", json={"achieved": False}).status_code == 200
    assert boss.delete(f"/api/dates/{date_id}").status_code == 200
    assert boss.post(f"/api/cards/{card_id}/move", json={"listId": list_id(admin_db, "研究"), "index": 0}).status_code == 200

    # 標籤與成員
    board_one = default_board_id(boss)
    created = boss.post("/api/labels", json={"boardId": board_one, "name": "緊急", "color": "red"}).json()
    label_id = created["labels"][0]["id"]
    assert boss.patch(f"/api/labels/{label_id}", json={"name": "很急"}).status_code == 200
    assert boss.patch(f"/api/labels/{label_id}", json={"color": "blue"}).status_code == 200
    assert boss.put(f"/api/cards/{card_id}/labels", json={"labelIds": [label_id]}).status_code == 200
    assert boss.put(f"/api/cards/{card_id}/labels", json={"labelIds": []}).status_code == 200
    assert boss.delete(f"/api/labels/{label_id}").status_code == 200
    assert boss.put(f"/api/cards/{card_id}/members", json={"usernames": ["staff"]}).status_code == 200
    assert boss.put(f"/api/cards/{card_id}/members", json={"usernames": []}).status_code == 200

    # 待辦清單
    checklist = boss.post(f"/api/cards/{card_id}/checklists", json={"title": "清單A"}).json()["checklists"][0]["id"]
    assert boss.patch(f"/api/checklists/{checklist}", json={"title": "清單B"}).status_code == 200
    other = boss.post(f"/api/cards/{card_id}/checklists", json={"title": "清單C"}).json()["checklists"][1]["id"]
    item = boss.post(f"/api/checklists/{checklist}/items", json={"text": "第一件"}).json()["itemId"]
    assert boss.patch(f"/api/items/{item}", json={"text": "第一件（改）"}).status_code == 200
    assert boss.patch(f"/api/items/{item}", json={"done": True}).status_code == 200
    assert boss.patch(f"/api/items/{item}", json={"done": False}).status_code == 200
    assert boss.post(f"/api/items/{item}/move", json={"checklistId": other, "index": 0}).status_code == 200
    assert boss.delete(f"/api/items/{item}").status_code == 200
    assert boss.delete(f"/api/checklists/{other}").status_code == 200

    # 附件與留言
    attachment = upload(boss, card_id, "規格.txt", b"hello").json()["attachments"][0]["id"]
    assert boss.delete(f"/api/attachments/{attachment}").status_code == 200
    # 企劃書：卡片對得到系統、附件檔名有「企劃書」→ 依編號自動新增代辦事項（一筆「依企劃書自動新增」）；重新讀取沒有新的就不再記
    plan_card = new_card(boss, "TODO系統 | 管理部")["id"]
    assert upload(boss, plan_card, "系統板企劃書.md", "> 版本：V1 · 簡稱：系統板\n\n## 分期\n\n### V1-S1 第一階段\n- [ ] V1-S1-01 第一件\n".encode()).status_code == 201
    assert boss.post(f"/api/cards/{plan_card}/plan-sync").status_code == 200
    boss.post(f"/api/cards/{card_id}/comments", json={"body": "先這樣"})
    first_comment = boss.get(f"/api/cards/{card_id}").json()["comments"][0]["id"]
    assert staff.post(f"/api/cards/{card_id}/comments", json={"body": "同意", "parentId": first_comment}).status_code == 201
    assert boss.patch(f"/api/comments/{first_comment}", json={"body": "先這樣吧"}).status_code == 200
    reply = next(c["id"] for c in boss.get(f"/api/cards/{card_id}").json()["comments"] if c["parentId"])
    assert boss.delete(f"/api/comments/{reply}").status_code == 200

    # 需求提報同步（系統自動）
    fake_portal.request()
    assert runner.run_once()["created"] == 1
    fake_portal.request(status="待排程")
    assert runner.run_once()["updated"] == 1

    assert boss.delete(f"/api/cards/{card_id}").status_code == 200
    assert boss.delete(f"/api/boards/{board}").status_code == 200

    seen = set(actions(admin_db))
    assert seen == set(history.ACTIONS), f"沒出現：{sorted(set(history.ACTIONS) - seen)}；多出來：{sorted(seen - set(history.ACTIONS))}"


# ── 紀錄的內容 ──────────────────────────────────────────────────────────

def test_history_outlives_the_card_and_keeps_the_names_of_the_time(boss, admin_db):
    card = new_card(boss, "報價單草稿")
    boss.patch(f"/api/cards/{card['id']}", json={"title": "報價單"})
    boss.patch(f"/api/lists/{list_id(admin_db, '開發')}", json={"title": "開發中"})
    assert boss.delete(f"/api/cards/{card['id']}").status_code == 200

    cur = admin_db.cursor()
    cur.execute(f"SELECT count(*) FROM {TEST_SCHEMA}.activities WHERE card_id = %s", (card["id"],))
    assert cur.fetchone()[0] == 0, "卡片的活動會跟著卡片消失"

    events = rows(admin_db, "card_id = %s", (card["id"],))
    assert [e["action"] for e in events] == ["card_created", "title_changed", "card_deleted"]
    created, renamed, deleted = events
    assert (created["card_title"], created["list_title"], created["board_title"]) == ("報價單草稿", "開發", "開發紀錄")
    assert renamed["card_title"] == "報價單", "改標題那一筆記的是改完之後的名稱"
    assert renamed["changes"] == [{"field": "標題", "before": "報價單草稿", "after": "報價單"}]
    assert (deleted["card_title"], deleted["list_title"]) == ("報價單", "開發中"), "列表改名之後，刪除那一筆用的是當時的新名稱，之前的紀錄維持舊名稱"
    assert created["list_title"] == "開發"
    assert deleted["summary"] == "刪除了卡片「報價單」"


def test_card_deletion_keeps_the_title_and_description(boss, admin_db):
    card = new_card(boss, "要刪的卡")
    boss.patch(f"/api/cards/{card['id']}", json={"description": "很重要的描述"})
    boss.delete(f"/api/cards/{card['id']}")
    deleted = rows(admin_db, "action = 'card_deleted'")[0]
    assert deleted["changes"] == [{"field": "標題", "before": "要刪的卡"}, {"field": "描述", "before": "很重要的描述"}]


def test_comment_content_is_kept_as_it_was_written(boss, staff, admin_db):
    card = new_card(boss, "留言測試")
    comment = staff.post(f"/api/cards/{card['id']}/comments", json={"body": "第一版"}).json()["comments"][0]
    staff.patch(f"/api/comments/{comment['id']}", json={"body": "第二版"})
    boss.delete(f"/api/comments/{comment['id']}")
    boss.delete(f"/api/cards/{card['id']}")

    added, edited, removed = rows(admin_db, "entity = 'comment'")
    assert (added["action"], edited["action"], removed["action"]) == ("comment_added", "comment_edited", "comment_deleted")
    assert added["changes"] == [{"field": "留言", "after": "第一版"}]
    assert edited["changes"] == [{"field": "留言", "before": "第一版", "after": "第二版"}]
    assert removed["changes"] == [{"field": "留言", "before": "第二版"}]
    assert removed["summary"] == "刪除了 管理部同仁 的留言" and removed["actor_username"] == "boss"
    assert {e["card_title"] for e in (added, edited, removed)} == {"留言測試"}, "卡片刪除之後，留言的紀錄與卡片名稱都還在"
    assert [e["actor_username"] for e in (added, edited)] == ["staff", "staff"]


def test_replying_records_who_was_replied_to(boss, staff, admin_db):
    card = new_card(boss)
    parent = boss.post(f"/api/cards/{card['id']}/comments", json={"body": "請看一下"}).json()["comments"][0]["id"]
    staff.post(f"/api/cards/{card['id']}/comments", json={"body": "好", "parentId": parent})
    reply = rows(admin_db, "action = 'comment_replied'")[0]
    assert reply["summary"] == "回覆了 管理部主管 的留言" and reply["actor_username"] == "staff"


def test_unchanged_edits_leave_no_history(boss, admin_db):
    card = new_card(boss, "不動")
    boss.patch(f"/api/cards/{card['id']}", json={"title": "不動", "description": ""})
    comment = boss.post(f"/api/cards/{card['id']}/comments", json={"body": "一樣"}).json()["comments"][0]["id"]
    boss.patch(f"/api/comments/{comment}", json={"body": "一樣"})
    lists = boss.get("/api/board").json()["lists"]
    boss.patch(f"/api/lists/{lists[0]['id']}", json={"title": lists[0]["title"]})
    boss.post(f"/api/lists/{lists[0]['id']}/move", json={"index": 0})  # 放回原位
    boss.post(f"/api/boards/{default_board_id(boss)}/move", json={"index": 0})
    assert actions(admin_db) == ["card_created", "comment_added"]


def test_checklist_items_are_history_only_not_card_activity(boss, admin_db):
    card = new_card(boss)
    checklist = boss.post(f"/api/cards/{card['id']}/checklists", json={"title": "清單"}).json()["checklists"][0]["id"]
    detail = boss.post(f"/api/checklists/{checklist}/items", json={"text": "做這件"}).json()["card"]
    assert "做這件" not in " ".join(a["message"] for a in detail["activities"]), "新增待辦項目不吵卡片的活動紀錄（跟原本一樣）"
    added = rows(admin_db, "action = 'item_added'")[0]
    assert added["summary"] == "在待辦清單「清單」新增了待辦事項「做這件」" and added["card_title"] == "測試卡片"


def test_reordering_does_not_count_but_moving_between_lists_does(boss, admin_db):
    card = new_card(boss, "搬", list_title="開發")
    boss.post(f"/api/cards/{card['id']}/move", json={"listId": list_id(admin_db, "開發"), "index": 0})  # 同一個列表換位置
    assert "card_moved" not in actions(admin_db)
    boss.post(f"/api/cards/{card['id']}/move", json={"listId": list_id(admin_db, "研究"), "index": 0})
    moved = rows(admin_db, "action = 'card_moved'")[0]
    assert moved["changes"] == [{"field": "列表", "before": "開發", "after": "研究"}] and moved["list_title"] == "研究"


def test_board_and_list_management_is_recorded_with_context(boss, admin_db):
    board = make_board(boss, "開會", "admin")
    boss.patch(f"/api/boards/{board}", json={"visibility": "all"})
    boss.post("/api/lists", json={"boardId": board, "title": "議程"})
    created, visibility, listed = rows(admin_db, f"board_id = {board}")
    assert created["summary"] == "新增了看板「開會」（只有管理部看得到）"
    assert visibility["summary"] == "將看板「開會」的可見範圍由「只有管理部」改為「全公司」"
    assert (listed["action"], listed["board_title"], listed["list_title"]) == ("list_created", "開會", "議程")


def test_system_actions_are_marked_as_system(boss, fake_portal, admin_db):
    fake_portal.request()
    assert runner.run_once()["created"] == 1
    event = rows(admin_db, "action = 'source_created'")[0]
    assert (event["source"], event["actor_username"], event["actor_name"], event["imported"]) == ("system", "system", "系統（自動）", False)
    assert event["list_title"] == "需求提報系統"


# ── 同成敗、只增不改 ────────────────────────────────────────────────────

def test_history_is_written_in_the_same_transaction_as_the_operation(boss, admin_db):
    card = new_card(boss)
    before = len(rows(admin_db))
    with pytest.raises(RuntimeError):
        with write_tx() as cur:
            history.record(cur, SYSTEM_ACTOR, "card_done", "不會留下", card_id=card["id"])
            raise RuntimeError("操作中途失敗")
    assert len(rows(admin_db)) == before, "操作回滾時，同一個交易裡的歷史也要一起回滾"
    # 真的 API：中途被擋下的操作（跨看板搬卡片）一筆都不會留下
    other = make_board(boss, "別的看板")
    boss.post("/api/lists", json={"boardId": other, "title": "別的列表"})
    foreign = boss.get(f"/api/board?boardId={other}").json()["lists"][0]["id"]
    before = len(rows(admin_db))
    assert boss.post(f"/api/cards/{card['id']}/move", json={"listId": foreign, "index": 0}).status_code == 422
    assert boss.patch(f"/api/cards/{card['id']}", json={"title": "改了", "dueDate": "2026-13-45"}).status_code == 422
    assert len(rows(admin_db)) == before
    assert boss.get(f"/api/cards/{card['id']}").json()["title"] == "測試卡片"


def test_the_application_account_can_only_insert_and_read(boss, admin_db):
    new_card(boss, "留下一筆")
    kwargs = admin_connect_kwargs()
    conn = psycopg2.connect(host=kwargs["host"], port=kwargs["port"], dbname=kwargs["dbname"], user=TEST_ROLE, password=TEST_PASSWORD)
    conn.autocommit = True
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT count(*) FROM {TEST_SCHEMA}.history_events")
        assert cur.fetchone()[0] >= 1
        for statement in (
            f"UPDATE {TEST_SCHEMA}.history_events SET summary = '被改了'",
            f"DELETE FROM {TEST_SCHEMA}.history_events",
            f"TRUNCATE {TEST_SCHEMA}.history_events",
        ):
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(statement)
        cur.execute(
            f"INSERT INTO {TEST_SCHEMA}.history_events (actor_username, source, action, entity, summary) VALUES ('x', 'manual', 'card_created', 'card', 's')"
        )
    finally:
        conn.close()
    assert "被改了" not in [e["summary"] for e in rows(admin_db)]


def test_database_rejects_bad_entities_and_sources(admin_db):
    cur = admin_db.cursor()
    for entity, source in (("galaxy", "manual"), ("card", "robot")):
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(
                f"INSERT INTO {TEST_SCHEMA}.history_events (actor_username, source, action, entity, summary) VALUES ('x', %s, 'card_created', %s, 's')",
                (source, entity),
            )


def test_unknown_actions_are_a_programming_error(admin_db):
    with pytest.raises(ValueError):
        with write_tx() as cur:
            history.record(cur, SYSTEM_ACTOR, "no_such_action", "x")


def test_ids_follow_time_order(boss, admin_db):
    for title in "ABCDE":
        new_card(boss, title)
    found = rows(admin_db)
    assert [e["id"] for e in found] == sorted(e["id"] for e in found)
    assert [e["occurred_at"] for e in found] == sorted(e["occurred_at"] for e in found)


# ── 權限 ────────────────────────────────────────────────────────────────

HISTORY_GETS = ["/api/history", "/api/history/meta", "/api/history/stats", "/api/history/export"]


@pytest.mark.parametrize("path", HISTORY_GETS)
def test_only_the_management_department_can_read_history(path, boss, viewer, anonymous):
    assert boss.get(path).status_code == 200
    assert viewer.get(path).status_code == 403
    assert anonymous.get(path).status_code == 401


def test_history_page_is_for_admins_only(boss, viewer, anonymous):
    assert boss.get("/history").status_code == 200
    denied = viewer.get("/history")
    assert denied.status_code == 403 and "管理部" in denied.text
    redirect = anonymous.get("/history", follow_redirects=False)
    assert redirect.status_code == 303 and redirect.headers["location"] == "/login?next=%2Fhistory"


def test_login_can_return_to_the_history_page():
    from backend.auth_routes import safe_next

    assert safe_next("/history") == "/history" and safe_next("/history?from=2026-11-01") == "/history?from=2026-11-01"
    for bad in ("/historyx", "//history", "/admin", "https://evil.example/history", "/history\\x"):
        assert safe_next(bad) == "/", bad


# ── 查詢 ────────────────────────────────────────────────────────────────

def test_filters_by_period_use_taiwan_time(boss, admin_db):
    insert_event(admin_db, "2026-11-01T15:59:59+00:00", summary="台灣時間 11/1 23:59:59")
    insert_event(admin_db, "2026-11-01T16:00:00+00:00", summary="台灣時間 11/2 00:00:00")
    insert_event(admin_db, "2026-11-02T15:59:59+00:00", summary="台灣時間 11/2 23:59:59")
    insert_event(admin_db, "2026-11-02T16:00:00+00:00", summary="台灣時間 11/3 00:00:00")
    result = boss.get("/api/history", params={"from": "2026-11-02", "to": "2026-11-02"}).json()
    assert [e["summary"] for e in result["events"]] == ["台灣時間 11/2 23:59:59", "台灣時間 11/2 00:00:00"]
    assert result["events"][1]["day"] == "2026-11-02" and result["events"][1]["time"] == "00:00:00"
    assert result["total"] == 2
    only_from = boss.get("/api/history", params={"from": "2026-11-03"}).json()
    assert [e["summary"] for e in only_from["events"]] == ["台灣時間 11/3 00:00:00"]
    only_to = boss.get("/api/history", params={"to": "2026-11-01"}).json()
    assert [e["summary"] for e in only_to["events"]] == ["台灣時間 11/1 23:59:59"]


def test_filters_by_member_board_kind_source_and_card(boss, admin_db):
    insert_event(admin_db, "2026-11-02T01:00:00+00:00", actor="boss", name="管理部主管", action="card_created", card_id=7, card_title="甲")
    insert_event(admin_db, "2026-11-02T02:00:00+00:00", actor="staff", name="管理部同仁", action="comment_added", board_id=2, board_title="開會", card_id=8, card_title="乙")
    insert_event(admin_db, "2026-11-02T03:00:00+00:00", actor="system", name="系統（自動）", action="source_created", source="system", card_id=9, card_title="丙")
    insert_event(admin_db, "2026-11-02T04:00:00+00:00", actor="boss", name="管理部主管", action="label_created")

    def found(**params):
        return sorted(e["action"] for e in boss.get("/api/history", params=params).json()["events"])

    assert found(actor="staff") == ["comment_added"]
    assert found(boardId=2) == ["comment_added"]
    assert found(group="card") == ["card_created", "source_created"]
    assert found(group="label") == ["label_created"]
    assert found(action="comment_added") == ["comment_added"]
    assert found(source="system") == ["source_created"] and found(source="manual") == ["card_created", "comment_added", "label_created"]
    assert found(cardId=8) == ["comment_added"]
    assert found(actor="boss", group="card") == ["card_created"]
    assert found(actor="nobody") == []


def test_keyword_search_covers_names_and_content_and_treats_wildcards_literally(boss, admin_db):
    insert_event(admin_db, "2026-11-02T01:00:00+00:00", summary="完成 100% 目標")
    insert_event(admin_db, "2026-11-02T02:00:00+00:00", summary="完成 1000 目標")
    insert_event(admin_db, "2026-11-02T03:00:00+00:00", summary="改名 a_b", card_title="")
    insert_event(admin_db, "2026-11-02T04:00:00+00:00", summary="改名 aXb")
    insert_event(admin_db, "2026-11-02T05:00:00+00:00", action="comment_added", summary="在卡片上留言", card_title="報價", changes=json.dumps([{"field": "留言", "after": "ERP 匯出欄位要補"}]))
    insert_event(admin_db, "2026-11-02T06:00:00+00:00", actor="staff", name="王小美", summary="其他")

    def found(q):
        return [e["summary"] for e in boss.get("/api/history", params={"q": q}).json()["events"]]

    assert found("100%") == ["完成 100% 目標"], "%要當成一般字元，不能當萬用字元"
    assert found("a_b") == ["改名 a_b"], "_要當成一般字元"
    assert found("匯出欄位") == ["在卡片上留言"], "留言內容（改前改後）也搜得到"
    assert found("報價") == ["在卡片上留言"], "卡片名稱"
    assert found("王小美") == ["其他"], "操作者"
    assert found("erp") == ["在卡片上留言"], "不分大小寫"


def test_pagination_walks_every_event_once(boss, admin_db):
    for minute in range(7):
        insert_event(admin_db, f"2026-11-02T01:0{minute}:00+00:00", summary=f"第 {minute} 筆")
    seen, before, pages = [], None, 0
    while True:
        params = {"limit": 3, **({"before": before} if before else {})}
        page = boss.get("/api/history", params=params).json()
        pages += 1
        seen += [e["summary"] for e in page["events"]]
        assert (page["total"] == 7) if before is None else (page["total"] is None), "只有第一頁數總筆數"
        if not page["hasMore"]:
            assert page["nextBefore"] is None
            break
        before = page["nextBefore"]
    assert pages == 3 and seen == [f"第 {n} 筆" for n in range(6, -1, -1)]


def test_events_link_back_to_live_cards_and_flag_deleted_ones(boss, admin_db):
    kept = new_card(boss, "還在")
    gone = new_card(boss, "已刪")
    boss.delete(f"/api/cards/{gone['id']}")
    events = boss.get("/api/history", params={"cardId": kept["id"]}).json()["events"]
    assert events[0]["cardExists"] is True and events[0]["cardBoardId"] == default_board_id(boss)
    deleted = boss.get("/api/history", params={"cardId": gone["id"]}).json()["events"]
    assert {e["cardExists"] for e in deleted} == {False} and {e["cardBoardId"] for e in deleted} == {None}
    assert deleted[0]["summary"] == "刪除了卡片「已刪」", "卡片已刪除，內容仍看得到"


def test_stats_facets_ignore_their_own_filter(boss, admin_db):
    insert_event(admin_db, "2026-11-02T01:00:00+00:00", actor="boss", name="管理部主管", action="card_created", board_id=1, board_title="開發紀錄")
    insert_event(admin_db, "2026-11-02T02:00:00+00:00", actor="boss", name="管理部主管", action="title_changed", board_id=1, board_title="開發紀錄")
    insert_event(admin_db, "2026-11-02T03:00:00+00:00", actor="staff", name="管理部同仁", action="comment_added", board_id=2, board_title="開會")
    insert_event(admin_db, "2026-11-02T04:00:00+00:00", actor="system", name="系統（自動）", action="source_created", source="system", board_id=1, board_title="開發紀錄")

    everything = boss.get("/api/history/stats").json()
    assert everything["total"] == 4
    assert {a["username"]: a["count"] for a in everything["actors"]} == {"boss": 2, "staff": 1, "system": 1}
    assert {b["id"]: b["count"] for b in everything["boards"]} == {1: 3, 2: 1}
    assert {g["group"]: g["count"] for g in everything["groups"]} == {"card": 3, "checklist": 0, "label": 0, "attachment": 0, "comment": 1, "structure": 0}
    assert everything["sources"] == {"manual": 3, "system": 1}

    mine = boss.get("/api/history/stats", params={"actor": "boss", "boardId": 1}).json()
    assert mine["total"] == 2
    assert {a["username"]: a["count"] for a in mine["actors"]} == {"boss": 2, "system": 1}, "成員那一欄略過成員篩選，才看得到別人各有多少"
    assert {b["id"]: b["count"] for b in mine["boards"]} == {1: 2}, "看板那一欄略過看板篩選，但成員篩選照常"
    assert mine["sources"]["manual"] == 2
    assert {a["action"]: a["count"] for a in mine["actions"]} == {"card_created": 1, "title_changed": 1}


def test_meta_lists_options_and_flags_deleted_boards(boss, admin_db):
    board = make_board(boss, "暫時的")
    boss.delete(f"/api/boards/{board}")
    meta = boss.get("/api/history/meta").json()
    assert meta["timezone"] == "Asia/Taipei" and meta["total"] == 2
    assert [(b["id"], b["title"], b["exists"]) for b in meta["boards"]] == [(board, "暫時的", False)]
    assert [a["username"] for a in meta["actors"]] == ["boss"]
    listed = {a["action"] for group in meta["groups"] for a in group["actions"]}
    assert listed == set(history.ACTIONS), "篩選選項要涵蓋所有操作類型"
    assert meta["firstDay"] == meta["lastDay"] == meta["today"]


def test_invalid_filters_are_refused(boss):
    for params in (
        {"from": "2026-13-40"}, {"from": "11/02"}, {"from": "2026-11-05", "to": "2026-11-01"},
        {"group": "nope"}, {"action": "nope"}, {"source": "robot"},
        {"q": "x" * (history_queries.MAX_KEYWORD + 1)},
    ):
        for path in ("/api/history", "/api/history/stats", "/api/history/export"):
            assert boss.get(path, params=params).status_code == 422, (path, params)
    for params in ({"limit": 0}, {"limit": 1000}, {"before": 0}):
        assert boss.get("/api/history", params=params).status_code == 422, params


# ── CSV 匯出 ────────────────────────────────────────────────────────────

def parse_csv(response):
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"].startswith('attachment; filename="todo-history-')
    assert response.content.startswith(b"\xef\xbb\xbf"), "要有 BOM，Excel 才會用 UTF-8 開"
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))


def test_export_follows_the_filters(boss, admin_db):
    insert_event(admin_db, "2026-11-02T01:00:00+00:00", actor="staff", name="管理部同仁", action="title_changed", summary="將標題由「甲」改為「乙」",
                 card_id=5, card_title="乙", list_title="開發", changes=json.dumps([{"field": "標題", "before": "甲", "after": "乙"}]))
    insert_event(admin_db, "2026-11-02T02:00:00+00:00", actor="system", name="系統（自動）", action="source_created", source="system", summary="系統建立")
    insert_event(admin_db, "2026-11-03T02:00:00+00:00", actor="boss", name="管理部主管", action="card_created", imported=True)
    table = parse_csv(boss.get("/api/history/export", params={"from": "2026-11-02", "to": "2026-11-02"}))
    assert table[0] == history_queries.CSV_HEADER and len(table) == 3
    newest, oldest = table[1], table[2]
    assert newest[:4] == ["2026-11-02 10:00:00", "系統（自動）", "系統自動", "系統建立需求卡片"]
    assert oldest[:4] == ["2026-11-02 09:00:00", "管理部同仁", "人工操作", "修改標題"]
    assert oldest[4:10] == ["開發紀錄", "開發", "乙", "將標題由「甲」改為「乙」", "標題：甲 → 乙", "5"]
    everything = parse_csv(boss.get("/api/history/export"))
    assert len(everything) == 4 and everything[1][10] == "是", "上線時匯入的舊活動有標示"
    assert len(parse_csv(boss.get("/api/history/export", params={"source": "system"}))) == 2


def test_export_neutralises_spreadsheet_formulas(boss, admin_db):
    insert_event(admin_db, "2026-11-02T01:00:00+00:00", actor="x", name="=HYPERLINK(\"http://evil\")", summary="+cmd", card_title="@SUM(A1)", list_title="-1+1")
    row = parse_csv(boss.get("/api/history/export"))[1]
    assert row[1].startswith("'=") and row[6].startswith("'@") and row[7].startswith("'+") and row[5].startswith("'-")


def test_export_says_so_when_it_hits_the_limit(boss, admin_db, monkeypatch):
    monkeypatch.setattr(history_queries, "EXPORT_LIMIT", 5)
    monkeypatch.setattr(history_queries, "EXPORT_BATCH", 2)
    for minute in range(8):
        insert_event(admin_db, f"2026-11-02T01:0{minute}:00+00:00", summary=f"第 {minute} 筆")
    table = parse_csv(boss.get("/api/history/export"))
    assert len(table) == 1 + 5 + 1 and "匯出上限 5 筆" in table[-1][0]
    assert [row[7] for row in table[1:6]] == [f"第 {n} 筆" for n in (7, 6, 5, 4, 3)]
    monkeypatch.setattr(history_queries, "EXPORT_LIMIT", 8)
    assert len(parse_csv(boss.get("/api/history/export"))) == 1 + 8, "剛好等於上限而沒有更多時，不加說明"


# ── 升級：既有的卡片活動帶進歷史 ────────────────────────────────────────

IMPORT_SCHEMA = "todo_history_mig_test"


def render_migration(name: str) -> str:
    sql = (SYSTEM_DIR / "migrations" / name).read_text(encoding="utf-8")
    return sql.replace("__SCHEMA__", IMPORT_SCHEMA).replace("__SVC_ROLE__", TEST_ROLE)


@pytest.fixture
def upgrade_cur():
    conn = psycopg2.connect(**admin_connect_kwargs())
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"DROP SCHEMA IF EXISTS {IMPORT_SCHEMA} CASCADE")
    cur.execute(f"CREATE SCHEMA {IMPORT_SCHEMA}")
    yield cur
    cur.execute(f"DROP SCHEMA IF EXISTS {IMPORT_SCHEMA} CASCADE")
    conn.close()


def test_existing_card_activities_become_the_start_of_the_history(upgrade_cur):
    cur = upgrade_cur
    for name in ("0001_init.sql", "0002_import_progress_updates.sql", "0003_boards.sql", "0004_user_backgrounds.sql", "0005_collaboration.sql"):
        cur.execute(render_migration(name))
    s = IMPORT_SCHEMA
    cur.execute(f"INSERT INTO {s}.boards (title, position, visibility) VALUES ('開會', 1, 'admin')")
    cur.execute(f"INSERT INTO {s}.lists (board_id, title, position) VALUES (2, '議程', 0)")
    cur.execute(f"SELECT id FROM {s}.lists WHERE title = '維護'")
    maintenance = cur.fetchone()[0]
    cur.execute(f"INSERT INTO {s}.cards (list_id, position, title) VALUES (%s, 0, '舊卡片') RETURNING id", (maintenance,))
    card = cur.fetchone()[0]
    cur.execute(f"INSERT INTO {s}.cards (list_id, position, title) VALUES ((SELECT id FROM {s}.lists WHERE title = '議程'), 0, '會議卡') RETURNING id")
    meeting_card = cur.fetchone()[0]
    legacy = [
        ("card_created", "boss", "管理部主管", "將這張卡片新增到「維護」", "card"),
        ("title_changed", "boss", "管理部主管", "將標題由「A」改為「舊卡片」", "card"),
        ("description_changed", "boss", "管理部主管", "更新了描述", "card"),
        ("due_changed", "boss", "管理部主管", "將到期日設為 2026-12-01", "card"),
        ("card_done", "boss", "管理部主管", "將這張卡片標示為完成", "card"),
        ("card_undone", "boss", "管理部主管", "取消了這張卡片的完成標示", "card"),
        ("card_moved", "boss", "管理部主管", "將這張卡片從「開發」移到「維護」", "card"),
        ("checklist_added", "boss", "管理部主管", "新增了待辦清單「清單」", "checklist"),
        ("checklist_removed", "boss", "管理部主管", "刪除了待辦清單「清單」", "checklist"),
        ("item_done", "boss", "管理部主管", "完成了待辦事項「甲」（清單）", "item"),
        ("item_undone", "boss", "管理部主管", "將待辦事項「甲」改回未完成（清單）", "item"),
        ("item_moved", "boss", "管理部主管", "將待辦事項「甲」從「清單」移到「清單二」", "item"),
        ("label_added", "boss", "管理部主管", "加上了標籤「緊急」", "label"),
        ("label_removed", "boss", "管理部主管", "移除了標籤「緊急」", "label"),
        ("member_added", "boss", "管理部主管", "將 王小明 加入這張卡片", "member"),
        ("member_removed", "boss", "管理部主管", "將 王小明 從這張卡片移除", "member"),
        ("attachment_added", "boss", "管理部主管", "新增了附件「a.pdf」", "attachment"),
        ("attachment_removed", "boss", "管理部主管", "刪除了附件「a.pdf」", "attachment"),
        ("source_created", "system", "", "系統自動從需求提報系統建立這張卡片", "card"),
        ("source_updated", "system", "系統（自動）", "系統自動更新需求資訊：處理狀態", "card"),
    ]
    # 故意讓插入順序與時間順序不同：歷史要照時間排
    for index, (kind, username, name, message, _entity) in reversed(list(enumerate(legacy))):
        cur.execute(
            f"INSERT INTO {s}.activities (card_id, actor_username, actor_name, kind, message, created_at) "
            "VALUES (%s, %s, %s, %s, %s, timestamptz '2026-11-01 00:00:00+00' + %s * interval '1 minute')",
            (card, username, name, kind, message, index),
        )
    cur.execute(
        f"INSERT INTO {s}.activities (card_id, actor_username, actor_name, kind, message, created_at) VALUES (%s, 'staff', '管理部同仁', 'card_created', '會議卡建立', '2026-11-01 05:00:00+00')",
        (meeting_card,),
    )

    cur.execute(render_migration("0006_history.sql"))

    cur.execute(f"SELECT action, entity, actor_username, actor_name, source, imported, board_title, list_title, card_title, summary, changes FROM {s}.history_events ORDER BY id")
    imported = cur.fetchall()
    assert len(imported) == len(legacy) + 1
    assert all(row[5] is True for row in imported), "全部標示為匯入"
    assert [row[0] for row in imported[:-1]] == [item[0] for item in legacy], "照時間先後排，不是照插入順序"
    for row, (kind, username, _name, message, entity) in zip(imported, legacy):
        assert row[1] == entity == history.ACTIONS[kind][0], f"{kind}：SQL 的對象種類要跟 history.ACTIONS 一致"
        assert row[9] == message and row[10] == []
        assert (row[6], row[7], row[8]) == ("開發紀錄", "維護", "舊卡片"), "名稱是帶入當下的名稱"
        assert row[4] == ("system" if username == "system" else "manual")
    assert [row[2:4] for row in imported if row[2] == "system"] == [("system", "系統（自動）")] * 2, "系統自動的紀錄補上顯示名稱"
    last = imported[-1]
    assert (last[2], last[6], last[7], last[8]) == ("staff", "開會", "議程", "會議卡")
    for kind in {item[0] for item in legacy}:
        assert kind in history.ACTIONS


def test_upgrading_an_empty_board_creates_an_empty_history(upgrade_cur):
    for name in ("0001_init.sql", "0002_import_progress_updates.sql", "0003_boards.sql", "0004_user_backgrounds.sql", "0005_collaboration.sql", "0006_history.sql"):
        upgrade_cur.execute(render_migration(name))
    upgrade_cur.execute(f"SELECT count(*) FROM {IMPORT_SCHEMA}.history_events")
    assert upgrade_cur.fetchone()[0] == 0
