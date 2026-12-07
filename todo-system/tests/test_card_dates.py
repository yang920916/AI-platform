"""卡片可以有多個、有種類的日期（管理部 TODO V6「卡片日期」）。

使用者的需求：一張卡片不只有到期日，還有開會日、階段截止、訪談…，希望可以同時設很多個、而且有種類。已確認的決定：
種類是固定幾種＋可自訂（階段截止、開會、訪談、其他）；每個日期都同步到成員的行事曆；逾期只算截止類（到期日與還沒達成的階段截止）。
這裡走真實的 API、真實的資料庫（真的 migration 與最小權限帳號）、真的行事曆對帳（中央 IAM 用假伺服器）與真的月報／系統板／知識庫查詢。
"""

from datetime import date, datetime, timezone

import pytest

from backend import learning_sources, progress_todo, reports
from backend.database import cursor, transaction
from tests.conftest import TEST_SCHEMA, make_board, make_client, new_card
from tests.test_calendar_sync import entries_of


def dates_of(card):
    return [(item["kind"], item["name"], item["date"], item["note"], item["achieved"]) for item in card["dates"]]


def add(client, card_id, kind, day, label="", note="", status=201):
    response = client.post(f"/api/cards/{card_id}/dates", json={"kind": kind, "label": label, "date": day, "note": note})
    assert response.status_code == status, response.text
    return response.json()


# ── 設定日期 ─────────────────────────────────────────────────────────────

def test_a_card_can_hold_many_dates_of_different_kinds_sorted_by_date(boss):
    card = new_card(boss, "新系統上線")
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-12-31"})
    add(boss, card["id"], "meeting", "2026-12-10", note="與客戶 A")
    add(boss, card["id"], "milestone", "2026-12-05", note="初稿")
    add(boss, card["id"], "interview", "2026-12-08")
    shown = add(boss, card["id"], "other", "2026-12-20", label="驗收")
    assert shown["dueDate"] == "2026-12-31", "到期日還是卡片自己的欄位，行為不變"
    assert dates_of(shown) == [
        ("milestone", "階段截止", "2026-12-05", "初稿", False), ("interview", "訪談", "2026-12-08", "", False),
        ("meeting", "開會", "2026-12-10", "與客戶 A", False), ("other", "驗收", "2026-12-20", "", False),
    ], "依日期排序；「其他」顯示使用者取的名稱"
    summary = next(c for item in boss.get("/api/board").json()["lists"] for c in item["cards"] if c["id"] == card["id"])
    assert dates_of(summary) == dates_of(shown) and summary["dueDate"] == "2026-12-31", "看板上的卡片摘要也帶著所有日期"


def test_the_same_kind_on_the_same_day_may_repeat_and_cards_without_dates_are_unchanged(boss):
    card = new_card(boss, "週會")
    add(boss, card["id"], "meeting", "2026-12-10", note="上午")
    shown = add(boss, card["id"], "meeting", "2026-12-10", note="下午")
    assert [item["note"] for item in shown["dates"]] == ["上午", "下午"]
    assert new_card(boss, "沒有日期")["dates"] == []


def test_other_needs_its_own_short_name_and_the_texts_have_limits(boss):
    card = new_card(boss, "驗證")
    assert "名稱" in add(boss, card["id"], "other", "2026-12-20", status=422)["detail"]
    assert "10" in add(boss, card["id"], "other", "2026-12-20", label="這個名稱超過十個字了喔喔", status=422)["detail"]
    assert "60" in add(boss, card["id"], "meeting", "2026-12-20", note="字" * 61, status=422)["detail"]
    assert dates_of(add(boss, card["id"], "other", "2026-12-20", label="  驗  收  ")) == [("other", "驗 收", "2026-12-20", "", False)], "名稱多餘的空白整理掉"
    shown = add(boss, card["id"], "meeting", "2026-12-21", label="不會用到的名稱")
    assert shown["dates"][1]["label"] == "" and shown["dates"][1]["name"] == "開會", "只有「其他」才有自己的名稱"
    for bad in ({"kind": "due", "date": "2026-12-20"}, {"kind": "party", "date": "2026-12-20"}, {"kind": "meeting", "date": "明天"}, {"kind": "meeting", "date": "2026-13-45"}):
        assert boss.post(f"/api/cards/{card['id']}/dates", json=bad).status_code == 422, bad
    assert boss.post("/api/cards/999999/dates", json={"kind": "meeting", "date": "2026-12-20"}).status_code == 404


def test_a_card_holds_at_most_twenty_dates_counting_the_due_date(boss):
    card = new_card(boss, "很多日期")
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-12-31"})
    for day in range(1, 20):
        add(boss, card["id"], "meeting", f"2026-12-{day:02d}")
    assert "20" in add(boss, card["id"], "meeting", "2026-12-25", status=409)["detail"], "到期日算一個：19 個其他日期就滿了"
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": None})
    assert len(add(boss, card["id"], "meeting", "2026-12-25")["dates"]) == 20, "清掉到期日就多出一個位子"


def test_a_date_can_be_changed_and_deleted_and_nothing_else_moves(boss):
    card = new_card(boss, "改日期")
    made = add(boss, card["id"], "meeting", "2026-12-10", note="初稿")
    date_id = made["dates"][0]["id"]
    changed = boss.patch(f"/api/dates/{date_id}", json={"date": "2026-12-12", "note": "改期", "kind": "interview"}).json()
    assert dates_of(changed) == [("interview", "訪談", "2026-12-12", "改期", False)]
    assert dates_of(boss.patch(f"/api/dates/{date_id}", json={"note": None}).json())[0][3] == "", "備註可以清掉"
    assert boss.patch(f"/api/dates/{date_id}", json={"kind": "other"}).status_code == 422, "改成「其他」要有名稱"
    assert boss.patch(f"/api/dates/{date_id}", json={"kind": None}).status_code == 422 and boss.patch(f"/api/dates/{date_id}", json={"date": None}).status_code == 422
    assert boss.patch("/api/dates/999999", json={"note": "x"}).status_code == 404 and boss.delete("/api/dates/999999").status_code == 404
    assert boss.delete(f"/api/dates/{date_id}").json()["dates"] == []


def test_only_milestones_can_be_marked_achieved_and_changing_the_kind_clears_it(boss):
    card = new_card(boss, "階段")
    milestone = add(boss, card["id"], "milestone", "2026-12-05")["dates"][0]["id"]
    meeting = add(boss, card["id"], "meeting", "2026-12-06")["dates"][1]["id"]
    assert boss.patch(f"/api/dates/{meeting}", json={"achieved": True}).status_code == 422, "開會不能勾已達成"
    assert dates_of(boss.patch(f"/api/dates/{milestone}", json={"achieved": True}).json())[0][4] is True
    assert dates_of(boss.patch(f"/api/dates/{milestone}", json={"kind": "meeting"}).json())[0][4] is False, "改成別的種類：已達成的標記跟著清掉"
    assert dates_of(boss.patch(f"/api/dates/{milestone}", json={"kind": "milestone", "achieved": True}).json())[0][4] is True
    assert dates_of(boss.patch(f"/api/dates/{milestone}", json={"achieved": False}).json())[0][4] is False


def test_deleting_the_card_deletes_its_dates(boss, admin_db):
    card = new_card(boss, "會被刪掉")
    add(boss, card["id"], "meeting", "2026-12-10")
    assert boss.delete(f"/api/cards/{card['id']}").status_code == 200
    cur = admin_db.cursor()
    cur.execute(f"SELECT count(*) FROM {TEST_SCHEMA}.card_dates")
    assert cur.fetchone()[0] == 0


# ── 權限 ────────────────────────────────────────────────────────────────

def test_readers_see_the_dates_but_cannot_change_them(boss, viewer):
    card = new_card(boss, "唯讀")
    date_id = add(boss, card["id"], "meeting", "2026-12-10")["dates"][0]["id"]
    assert dates_of(viewer.get(f"/api/cards/{card['id']}").json()) == [("meeting", "開會", "2026-12-10", "", False)]
    assert viewer.post(f"/api/cards/{card['id']}/dates", json={"kind": "meeting", "date": "2026-12-11"}).status_code == 403
    assert viewer.patch(f"/api/dates/{date_id}", json={"note": "x"}).status_code == 403
    assert viewer.delete(f"/api/dates/{date_id}").status_code == 403
    assert len(boss.get(f"/api/cards/{card['id']}").json()["dates"]) == 1, "什麼都沒變"


def test_dates_on_an_admin_only_board_stay_hidden_from_readers(boss, viewer):
    board_id = make_board(boss, "管理部專用", "admin")
    list_id = boss.post("/api/lists", json={"boardId": board_id, "title": "列表"}).json()["lists"][0]["id"]
    card = boss.post("/api/cards", json={"listId": list_id, "title": "機密會議"}).json()
    add(boss, card["id"], "meeting", "2026-12-10")
    assert viewer.get(f"/api/cards/{card['id']}").status_code == 404
    assert "dates" in boss.get(f"/api/cards/{card['id']}").json()


# ── 活動與歷史 ──────────────────────────────────────────────────────────

def test_every_change_is_written_to_the_card_activity_and_the_history(boss, admin_db):
    card = new_card(boss, "留下紀錄")
    made = add(boss, card["id"], "milestone", "2026-12-05", note="初稿")
    date_id = made["dates"][0]["id"]
    boss.patch(f"/api/dates/{date_id}", json={"date": "2026-12-08"})
    boss.patch(f"/api/dates/{date_id}", json={"achieved": True})
    boss.patch(f"/api/dates/{date_id}", json={"achieved": False})
    shown = boss.delete(f"/api/dates/{date_id}").json()
    messages = [item["message"] for item in shown["activities"] if item["kind"].startswith("date_")][::-1]  # 卡片活動是新的在前
    assert messages == [
        "新增了日期：階段截止 2026-12-05（初稿）", "將日期「階段截止 2026-12-05（初稿）」改為「階段截止 2026-12-08（初稿）」",
        "勾選了「階段截止 2026-12-08（初稿）」已達成", "取消勾選「階段截止 2026-12-08（初稿）」已達成", "刪除了日期：階段截止 2026-12-08（初稿）",
    ]
    cur = admin_db.cursor()
    cur.execute(f"SELECT action, actor_username, changes FROM {TEST_SCHEMA}.history_events WHERE action LIKE 'date_%' ORDER BY id")
    rows = cur.fetchall()
    assert [row[0] for row in rows] == ["date_added", "date_changed", "date_achieved", "date_unachieved", "date_removed"]
    assert all(row[1] == "boss" for row in rows)
    assert rows[1][2][0]["before"] == "階段截止 2026-12-05（初稿）" and rows[1][2][0]["after"] == "階段截止 2026-12-08（初稿）", "改前改後都留著"


# ── 行事曆（每個日期都同步）──────────────────────────────────────────────

def test_every_date_becomes_a_calendar_entry_for_each_member_with_its_kind_in_the_title(boss, fake_iam, calendar_sync):
    card = new_card(boss, "新系統驗收")
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-12-31"})
    boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff", "viewer"]})
    meeting = add(boss, card["id"], "meeting", "2026-12-10", note="與客戶 A")["dates"][0]["id"]
    milestone = add(boss, card["id"], "milestone", "2026-12-20")["dates"][1]["id"]
    other = add(boss, card["id"], "other", "2026-12-25", label="驗收")["dates"][2]["id"]
    assert calendar_sync.run_once()["ok"]
    entries = entries_of(fake_iam)
    assert len(entries) == 8, "到期日加三個其他日期，每個日期每位成員一筆"
    assert entries[f"card-{card['id']}:staff"]["title"] == "【TODO】新系統驗收" and entries[f"card-{card['id']}:staff"]["date"] == "2026-12-31", "到期日的 ref 與標題跟以前完全一樣"
    assert entries[f"card-{card['id']}:d{meeting}:staff"]["title"] == "【TODO】【開會】新系統驗收（與客戶 A）"
    assert entries[f"card-{card['id']}:d{meeting}:viewer"]["date"] == "2026-12-10"
    assert entries[f"card-{card['id']}:d{milestone}:staff"]["title"] == "【TODO】【階段截止】新系統驗收"
    assert entries[f"card-{card['id']}:d{other}:staff"]["title"] == "【TODO】【驗收】新系統驗收"
    assert all(entry["path"] == f"/?board=1&card={card['id']}" for entry in entries.values())


def test_done_cards_and_achieved_milestones_are_marked_done_and_removed_dates_disappear(boss, fake_iam, calendar_sync):
    card = new_card(boss, "完成與否")
    boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff"]})
    meeting = add(boss, card["id"], "meeting", "2026-12-10")["dates"][0]["id"]
    milestone = add(boss, card["id"], "milestone", "2026-12-20")["dates"][1]["id"]
    calendar_sync.run_once()
    assert {ref: entry["done"] for ref, entry in entries_of(fake_iam).items()} == {f"card-{card['id']}:d{meeting}:staff": False, f"card-{card['id']}:d{milestone}:staff": False}

    boss.patch(f"/api/dates/{milestone}", json={"achieved": True})
    calendar_sync.run_once()
    assert entries_of(fake_iam)[f"card-{card['id']}:d{milestone}:staff"]["done"] is True and entries_of(fake_iam)[f"card-{card['id']}:d{meeting}:staff"]["done"] is False

    boss.patch(f"/api/cards/{card['id']}", json={"done": True})
    calendar_sync.run_once()
    assert all(entry["done"] for entry in entries_of(fake_iam).values()), "卡片完成：所有日期都標成完成"

    boss.delete(f"/api/dates/{meeting}")
    calendar_sync.run_once()
    assert set(entries_of(fake_iam)) == {f"card-{card['id']}:d{milestone}:staff"}, "刪掉的日期從行事曆消失"
    boss.delete(f"/api/dates/{milestone}")
    calendar_sync.run_once()
    assert entries_of(fake_iam) == {}


def test_a_card_with_only_other_dates_and_no_members_goes_to_whoever_set_the_last_date(boss, fake_iam, calendar_sync):
    staff = make_client("staff", ["TODO:admin"], "管理部同仁")
    card = new_card(boss, "只有開會日")
    date_id = add(staff, card["id"], "meeting", "2026-12-10")["dates"][0]["id"]
    add(boss, card["id"], "interview", "2026-12-11")
    calendar_sync.run_once()
    assert {entry["username"] for entry in entries_of(fake_iam).values()} == {"boss"}, "最後設定日期的人（沒有到期日也一樣）"
    assert f"card-{card['id']}:d{date_id}:boss" in entries_of(fake_iam)


def test_dates_on_an_admin_only_board_only_go_to_admin_members(boss, fake_iam, calendar_sync):
    board_id = make_board(boss, "管理部專用", "admin")
    list_id = boss.post("/api/lists", json={"boardId": board_id, "title": "列表"}).json()["lists"][0]["id"]
    card = boss.post("/api/cards", json={"listId": list_id, "title": "機密會議"}).json()
    boss.put(f"/api/cards/{card['id']}/members", json={"usernames": ["staff", "viewer"]})
    add(boss, card["id"], "meeting", "2026-12-10")
    calendar_sync.run_once()
    assert {entry["username"] for entry in entries_of(fake_iam).values()} == {"staff"}, "一般同仁（viewer）的行事曆不會出現這張卡片的標題"


# ── 逾期只看截止類 ──────────────────────────────────────────────────────

def overdue_and_upcoming(reference=date(2026, 12, 10)):
    with transaction() as conn:
        cur = cursor(conn)
        overdue = reports._due_cards(cur, "on_date < %s", (reference,), reference)
        upcoming = reports._due_cards(cur, "on_date >= %s AND on_date < %s", (date(2026, 12, 11), date(2027, 1, 1)), None)
    return overdue, upcoming


def test_a_past_meeting_or_interview_is_never_overdue(boss):
    card = new_card(boss, "開完會")
    add(boss, card["id"], "meeting", "2026-12-01")
    add(boss, card["id"], "interview", "2026-12-02")
    add(boss, card["id"], "other", "2026-12-03", label="驗收")
    overdue, upcoming = overdue_and_upcoming()
    assert overdue == [] and upcoming == []


def test_an_unmet_milestone_makes_the_card_overdue_and_achieving_it_does_not(boss):
    card = new_card(boss, "階段截止")
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-12-31"})
    milestone = add(boss, card["id"], "milestone", "2026-12-05")["dates"][0]["id"]
    overdue, upcoming = overdue_and_upcoming()
    assert [(item["cardId"], item["dueDate"], item["dueKind"], item["dueLabel"], item["daysOverdue"]) for item in overdue] == [(card["id"], "2026-12-05", "milestone", "階段截止", 5)]
    assert [(item["cardId"], item["dueDate"], item["dueLabel"]) for item in upcoming] == [(card["id"], "2026-12-31", "到期")], "還沒到的到期日照舊在「即將到期」"
    boss.patch(f"/api/dates/{milestone}", json={"achieved": True})
    overdue, _ = overdue_and_upcoming()
    assert overdue == [], "勾了已達成就不算逾期"


def test_the_plain_due_date_behaves_exactly_as_before_and_done_cards_are_left_out(boss):
    late, fine, done = new_card(boss, "逾期"), new_card(boss, "沒到"), new_card(boss, "做完了")
    boss.patch(f"/api/cards/{late['id']}", json={"dueDate": "2026-12-01"})
    boss.patch(f"/api/cards/{fine['id']}", json={"dueDate": "2026-12-20"})
    boss.patch(f"/api/cards/{done['id']}", json={"dueDate": "2026-12-02"})
    add(boss, done["id"], "milestone", "2026-12-03")
    boss.patch(f"/api/cards/{done['id']}", json={"done": True})
    overdue, upcoming = overdue_and_upcoming()
    assert [(item["cardId"], item["dueDate"], item["dueLabel"], item["daysOverdue"]) for item in overdue] == [(late["id"], "2026-12-01", "到期", 9)]
    assert [(item["cardId"], item["dueDate"], item["dueLabel"]) for item in upcoming] == [(fine["id"], "2026-12-20", "到期")]


def test_a_card_is_listed_once_even_with_several_deadlines(boss):
    card = new_card(boss, "好幾個截止")
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-12-01"})
    add(boss, card["id"], "milestone", "2026-11-20")
    add(boss, card["id"], "milestone", "2026-11-25")
    overdue, _ = overdue_and_upcoming()
    assert [(item["cardId"], item["dueDate"]) for item in overdue] == [(card["id"], "2026-11-20")], "只列最早的那一個"


# ── 系統板（逾期標示）與知識庫 ────────────────────────────────────────────

def test_the_system_board_uses_the_nearest_unmet_deadline_and_ignores_meetings(boss):
    plain, staged, meeting_only, achieved = (new_card(boss, f"系統板 {name}") for name in ("單純", "階段", "只有開會", "已達成"))
    boss.patch(f"/api/cards/{plain['id']}", json={"dueDate": "2026-12-31"})
    boss.patch(f"/api/cards/{staged['id']}", json={"dueDate": "2026-12-31"})
    add(boss, staged["id"], "milestone", "2026-12-05")
    add(boss, meeting_only["id"], "meeting", "2026-12-06")
    done_one = add(boss, achieved["id"], "milestone", "2026-12-07")["dates"][0]["id"]
    boss.patch(f"/api/cards/{achieved['id']}", json={"dueDate": "2026-12-30"})
    boss.patch(f"/api/dates/{done_one}", json={"achieved": True})
    due = {card["title"]: card["due_date"] for card in progress_todo.load_cards()}
    assert {title: (day.isoformat() if day else None) for title, day in due.items()} == {
        "系統板 單純": "2026-12-31", "系統板 階段": "2026-12-05", "系統板 只有開會": None, "系統板 已達成": "2026-12-30",
    }


def test_the_knowledge_text_carries_the_other_dates_with_their_kind(boss):
    card = new_card(boss, "讀進知識庫")
    boss.patch(f"/api/cards/{card['id']}", json={"dueDate": "2026-12-31"})
    boss.post(f"/api/cards/{card['id']}/comments", json={"body": "確認過需求了"})
    add(boss, card["id"], "meeting", "2026-12-10", note="與客戶 A")
    stage = add(boss, card["id"], "milestone", "2026-12-05")["dates"][0]["id"]
    boss.patch(f"/api/dates/{stage}", json={"achieved": True})
    gathered = learning_sources.gather(None, datetime.now(timezone.utc), [])
    text = "\n".join(unit.text for unit in gathered.units)
    assert "｜到期日：2026-12-31" in text
    assert "｜其他日期：階段截止 2026-12-05（已達成）；開會 2026-12-10（與客戶 A）" in text
