"""工具間首頁（/portal）「行程總覽」與「今日事項」：測真正的函式與真正的 Postgres。

資料一律走真正的入口建立：使用者的事件／備忘錄用 create_calendar_event，各子系統同步進來的有日期項目
走真正的 /api/client-calendar-sync，畫面用真正登入後的 /portal。

執行方式跟 tests/run_tests.py 相同（要連 Postgres；central-iam 的 .venv 為主）：
    cd tests && python -u test_portal_schedule.py
"""

import hashlib
import os
import sys
import time
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(__file__))
from run_tests import IAM_DIR, TEST_SCHEMA, check, setup_iam_test_schema, teardown_iam_test_schema  # noqa: E402


def day_ts(day: date, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(day.year, day.month, day.day, hour, minute).timestamp())


def test_portal_schedule():
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url
    iam_db_module.init_db()
    from iam.db import db
    from iam.calendar_service import create_calendar_event
    from iam.portal_schedule import MAX_ITEMS_PER_GROUP, UPCOMING_DAYS, build_schedule

    secrets_by_client = {"todo": "test-todo-secret", "mk-dashboard": "test-mk-secret"}
    admin_cli.create_client("todo", "管理部 TODO", secrets_by_client["todo"], ["http://127.0.0.1:8009/auth/callback"])
    admin_cli.create_client("mk-dashboard", "行銷課專案管理平台", secrets_by_client["mk-dashboard"], ["http://127.0.0.1:8008/auth/callback"])
    for username, display in (("viewer", "一般同仁"), ("other", "別的同仁")):
        admin_cli.create_user(username, display, "CorrectHorse!2026")
    admin_cli.grant("viewer", "todo", "TODO:user")
    admin_cli.grant("viewer", "mk-dashboard", "MK_Dashboard:user")
    admin_cli.grant("other", "todo", "TODO:user")
    with db() as conn:
        conn.execute("UPDATE users SET department='業務部' WHERE username='viewer'")
        conn.execute("UPDATE users SET department='研發部' WHERE username='other'")
        ids = {row["username"]: str(row["id"]) for row in conn.execute("SELECT id, username FROM users").fetchall()}

    today = date.today()
    tomorrow = today + timedelta(days=1)

    def make(owner, title, day, *, hour=None, end_day=None, entry_type="event", visibility="company", department=None,
             status="in_progress", due_on=None, tag="orange"):
        all_day = hour is None
        starts = day_ts(day, 0, 0) if all_day else day_ts(day, hour, 0)
        last = end_day or day
        ends = day_ts(last, 23, 59) if all_day else day_ts(last, hour + 1, 0)
        if entry_type == "memo":
            visibility, department, due_on = "private", None, due_on or day
        return create_calendar_event(
            ids[owner], title, "", "", all_day, starts, ends, visibility, department, tag, None,
            status=status, due_on=due_on, entry_type=entry_type,
        )

    # 使用者自己的行事曆項目與別人分享的事件
    make("viewer", "今天十點的業務會議", today, hour=10)
    make("viewer", "今天記得帶報價單", today, entry_type="memo", tag="red")
    make("other", "全公司月會（明天全天）", tomorrow)
    make("viewer", "跨三天的展覽", today - timedelta(days=1), end_day=today + timedelta(days=1))
    make("other", "最後一天的事件", today + timedelta(days=UPCOMING_DAYS))
    make("other", "超出七天的事件", today + timedelta(days=UPCOMING_DAYS + 1))
    make("other", "研發部內部會議", today, hour=15, visibility="department", department="研發部")
    make("other", "別人的私人備忘錄", today, entry_type="memo")
    make("other", "已取消的事件", today, hour=9, status="cancelled")
    make("viewer", "已經完成的備忘錄", today, entry_type="memo", status="completed")
    make("viewer", "<script>alert(1)</script>", tomorrow, hour=9)
    # 逾期：自己的進行中備忘錄、到期日已過；完成的、太久以前的、別人的不算
    make("viewer", "昨天沒做完的備忘錄", today - timedelta(days=1), entry_type="memo")
    make("viewer", "三天前就完成的備忘錄", today - timedelta(days=3), entry_type="memo", status="completed")
    make("viewer", "兩個月前的備忘錄", today - timedelta(days=60), entry_type="memo")
    make("other", "別人逾期的備忘錄", today - timedelta(days=2), entry_type="memo")

    # 各子系統同步進來的有日期項目（走真正的 /api/client-calendar-sync）
    def sync(client, entries):
        response = TestClient(iam.app).post(
            "/api/client-calendar-sync",
            json={"client_id": client, "client_secret": secrets_by_client[client], "entries": entries},
        )
        assert response.status_code == 200, response.text
        return response.json()

    def entry(ref, username, title, day, done=False, path="/?board=1&card=7"):
        return {"ref": ref, "username": username, "title": title, "date": day.isoformat(), "done": done, "path": path}

    sync("todo", [
        entry("card-7:viewer", "viewer", "撰寫部署手冊", today, path="/?board=1&card=7"),
        entry("card-8:viewer", "viewer", "月底備份檢查", today + timedelta(days=3), path="/?board=1&card=8"),
        entry("card-9:viewer", "viewer", "上週就該交的報告", today - timedelta(days=4), path="/?board=1&card=9"),
        entry("card-7:other", "other", "別人的卡片", today, path="/?board=1&card=7"),
    ])
    sync("mk-dashboard", [
        entry("task-1:viewer", "viewer", "【任務】展場看板設計（秋季展）", tomorrow, path="/?task=abc"),
        entry("task-2:viewer", "viewer", "【任務】今天截止的行銷任務", today, path="/?task=def"),
    ])

    viewer_id = ids["viewer"]
    schedule = build_schedule(None, viewer_id, "業務部", today)

    def titles(group):
        return [item["title"] for item in schedule[group]]

    # ── 分組與可見範圍 ──
    check(
        set(titles("today")) == {"今天十點的業務會議", "跨三天的展覽", "今天記得帶報價單", "撰寫部署手冊", "已經完成的備忘錄", "【任務】今天截止的行銷任務"},
        "今天：自己的事件、備忘錄、進行中的跨日事件、各系統同步進來的到期項目",
    )
    check(titles("today")[0] == "今天十點的業務會議", "同一天有明確時間的事項排在最前面")
    check(
        not any(t in titles("today") + titles("upcoming") for t in ("研發部內部會議", "別人的私人備忘錄", "已取消的事件", "別人的卡片")),
        "別的部門的事件、別人的私人備忘錄、已取消的事件、別人的 TODO 卡片都不會出現",
    )
    check(
        {"全公司月會（明天全天）", "<script>alert(1)</script>", "【任務】展場看板設計（秋季展）", "月底備份檢查", "最後一天的事件"} <= set(titles("upcoming")),
        "接下來 7 天：全公司事件、其他系統同步的到期項目、第 7 天當天的事件",
    )
    check("超出七天的事件" not in titles("upcoming"), "第 8 天以後的事件不在接下來 7 天裡")
    check(
        sorted(titles("overdue")) == ["上週就該交的報告", "昨天沒做完的備忘錄"],
        "逾期：進行中、到期日已過、30 天內、自己的項目；完成的、太久以前的、別人的不算",
    )
    check([item["day"] for item in schedule["upcoming"]] == sorted(item["day"] for item in schedule["upcoming"]), "接下來 7 天依日期排序")

    by_title = {item["title"]: item for item in schedule["today"] + schedule["upcoming"] + schedule["overdue"]}
    multi_day = by_title["跨三天的展覽"]
    check(multi_day["when"].startswith("進行中") and "至" in multi_day["when"], "昨天開始、還沒結束的跨日事件標示「進行中 至 m/d」")
    check(by_title["已經完成的備忘錄"]["done"] is True and by_title["今天記得帶報價單"]["done"] is False, "完成的項目標記為完成（畫面劃線）")
    todo_item = by_title["撰寫部署手冊"]
    check(
        todo_item["source_label"] == "管理部 TODO" and todo_item["source_key"] == "todo" and todo_item["external"] is True
        and todo_item["when"] == "到期" and todo_item["kind"] == "memo",
        "同步進來的項目標示來源系統，不冒充使用者自己的備忘錄",
    )
    check(by_title["昨天沒做完的備忘錄"]["when"] == "逾期 1 天" and by_title["上週就該交的報告"]["when"] == "逾期 4 天", "逾期天數正確")
    check(
        [source["key"] for source in schedule["sources"]] == ["calendar", "mk-dashboard", "todo"],
        "來源清單：行事曆在最前面，其他系統依代號排序",
    )
    check(len({source["color"] for source in schedule["sources"]}) == 3, "每個來源各有一個顏色")
    check(schedule["truncated"] is False, "筆數少時不會顯示「只列出一部分」")

    # ── 提醒：TODO 照行事曆既有規則提醒；MK_Dashboard 自己有每日提醒，行事曆不重複通知 ──
    from routes.notifications import ensure_calendar_notifications

    ensure_calendar_notifications(viewer_id)
    with db() as conn:
        reminder_messages = [row["message"] for row in conn.execute(
            "SELECT message FROM notifications WHERE user_id=? AND external_ref LIKE ?", (viewer_id, "calendar-%")
        ).fetchall()]
    check(any("撰寫部署手冊" in message for message in reminder_messages), "管理部 TODO 的到期項目照行事曆既有規則提醒")
    check(not any("今天截止的行銷任務" in message for message in reminder_messages), "行銷課的項目行事曆不另外提醒（它自己有每日提醒）")
    check(any("昨天沒做完的備忘錄" in message for message in reminder_messages), "使用者自己的備忘錄照常提醒，不受影響")

    # ── 畫面：真正登入後的 /portal ──
    client = TestClient(iam.app)
    raw = "test-session-portal-schedule"
    now = int(time.time())
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (hashlib.sha256(raw.encode()).hexdigest(), viewer_id, now + 3600, now, now),
        )
    client.cookies.set("iam_session", raw)
    page = client.get("/portal")
    text = page.text
    check(page.status_code == 200 and 'id="schedule-section"' in text and "行程總覽" in text, "系統總覽有「行程總覽」區塊")
    check("今日事項" in text and "今日備忘" not in text, "天氣卡片的小區塊改為「今日事項」")
    check("撰寫部署手冊" in text and "今天十點的業務會議" in text, "今日事項與行程總覽都列出今天的事項")
    check(
        'href="http://testserver:8009/?board=1&amp;card=7"' in text and 'href="http://testserver:8008/?task=abc"' in text,
        "同步進來的項目連回來源系統那一筆（依目前的網址組出完整連結）",
    )
    check(f'href="/calendar?date={today.isoformat()}&amp;event=' in text, "使用者自己的項目連到行事曆那一筆")
    check(text.count('class="schedule-chip"') == 3 and 'data-source="todo"' in text and 'data-source="mk-dashboard"' in text, "依來源篩選的按鈕有三個")
    check("已逾期" in text and "另有 2 項已逾期" in text, "有逾期項目時多一組「已逾期」，今日事項也提示筆數")
    check("<script>alert(1)</script>" not in text and "&lt;script&gt;alert(1)&lt;/script&gt;" in text, "標題裡的 HTML 會被跳脫，不會變成腳本")
    check("別人的卡片" not in text and "別人的私人備忘錄" not in text and "研發部內部會議" not in text, "畫面不會露出別人的資料")
    check(text.count("schedule-section") >= 3 and "portal-schedule-hidden-sources" in text, "篩選腳本與樣式隨頁面載入")

    # ── 沒有任何項目：區塊仍在，顯示空狀態，不報錯 ──
    empty_schedule = build_schedule(None, ids["other"], "研發部", today + timedelta(days=200))
    check(empty_schedule["today"] == [] and empty_schedule["upcoming"] == [] and empty_schedule["overdue"] == [], "沒有項目時三組都是空的")
    from iam.portal_schedule import schedule_section_html
    empty_html = schedule_section_html(empty_schedule)
    check("今天沒有排定的事項" in empty_html and "schedule-chip" not in empty_html and "已逾期" not in empty_html, "空狀態：沒有篩選按鈕也沒有逾期組")

    # ── 項目太多：只列最近的一部分並提示去行事曆 ──
    for index in range(MAX_ITEMS_PER_GROUP + 5):
        make("viewer", f"大量事項 {index:03d}", tomorrow, hour=8)
    crowded = build_schedule(None, viewer_id, "業務部", today)
    check(len(crowded["upcoming"]) == MAX_ITEMS_PER_GROUP and crowded["truncated"] is True, "單組超過上限時截斷並標記")
    check("完整內容請到" in schedule_section_html(crowded), "截斷時提示到行事曆查看完整內容")

    # ── 日期邊界：跨日的長事件只在最前面那天列一次 ──
    check(sum(1 for item in crowded["today"] + crowded["upcoming"] if item["title"] == "跨三天的展覽") == 1, "跨日事件不會每天重複列出")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


if __name__ == "__main__":
    test_portal_schedule()
    print("ALL PASS")
