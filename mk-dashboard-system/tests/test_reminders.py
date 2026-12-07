"""第三期：每天 8:30 的站內提醒（內容、收件人、排程、重試、補送期限、後台）。

時間都是傳進去的（tick(now)），所以不用等到早上八點就能完整測試；日期固定在 2026-11-04（星期三）。"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from backend import maintenance
from backend.config import config
from backend.reminders import admin as reminder_admin
from backend.reminders import digest, runner

from .conftest import USER, make_client, member_data, op, project_data, task_data, uid

TZ = ZoneInfo("Asia/Taipei")
TODAY = date(2026, 11, 4)  # 星期三


def at(hour=8, minute=30, day=TODAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


def due(days):
    return (TODAY + timedelta(days=days)).isoformat()


def build_world(boss):
    """阿花是專案 A 的負責人；MAX 負責 A、B 的大部分任務；專案 B 沒有負責人。"""
    ids = {}
    ops = [
        op("role", "create", name="2D設計"),
        op("role", "create", name="3D設計"),
        op("member", "upsert", id=uid(), data=member_data("阿花", "e0002", ["2D設計", "3D設計"])),
        op("member", "upsert", id=uid(), data=member_data("Maxine", "e0004", ["2D設計", "3D設計"])),
        op("project", "upsert", id=uid(), data=project_data("專案A", owner="阿花")),
        op("project", "upsert", id=uid(), data=project_data("專案B")),
    ]
    tasks = {
        "T1": ("專案A", "Maxine", "todo", -2),     # 逾期 2 天
        "T2": ("專案A", "阿花", "doing", 0),    # 今天到期（阿花自己的任務，也是她專案的任務）
        "T3": ("專案A", "Maxine", "blocked", 3),   # 卡關（還沒到期）
        "T4": ("專案B", "Maxine", "todo", 2),      # 3 天內到期
        "T5": ("專案B", "Maxine", "todo", 4),      # 還早，不提醒
        "T6": ("專案B", "", "todo", -1),        # 逾期但沒人負責、專案也沒有負責人：沒有收件人
        "T7": ("專案A", "Maxine", "done", -5),     # 已完成，不提醒
        "T8": ("專案A", "Maxine", "blocked", -1),  # 逾期又卡關：只出現一次
        "T9": ("專案A", "", "todo", 0),         # 專案 A 裡沒人負責的任務，今天到期：專案負責人看得到
    }
    for key, (project, owner, status, days) in tasks.items():
        ids[key] = uid()
        role = "3D設計" if owner == "Maxine" else "2D設計"
        ops.append(op("task", "upsert", id=ids[key], data=task_data(project=project, title=key, role=role, owner=owner, status=status, due=due(days))))
    response = boss.post("/api/changes", json={"ops": ops})
    assert response.status_code == 200, response.text
    return ids


def digests_of(admin_db_cursor_factory):
    from backend.database import cursor, transaction

    with transaction() as conn:
        return digest.collect(cursor(conn), TODAY)


def runs(admin_db):
    cur = admin_db.cursor()
    cur.execute("SELECT run_date, status, recipients, sent, failed FROM mk_dashboard_test.reminder_runs ORDER BY run_date")
    return cur.fetchall()


def deliveries(admin_db):
    cur = admin_db.cursor()
    cur.execute("SELECT username, status, attempts, last_error FROM mk_dashboard_test.reminder_deliveries ORDER BY username")
    return cur.fetchall()


# ---------------------------------------------------------------- 哪些任務、提醒誰

@pytest.mark.parametrize(
    "status, days, expected",
    [
        ("done", -3, None), ("done", 0, None), ("todo", -1, "overdue"), ("doing", -30, "overdue"),
        ("todo", 0, "today"), ("blocked", 0, "today"), ("blocked", -1, "overdue"),
        ("todo", 1, "soon"), ("todo", 3, "soon"), ("todo", 4, None),
        ("blocked", 3, "blocked"), ("blocked", 10, "blocked"), ("blocked", None, "blocked"), ("todo", None, None),
    ],
)
def test_classification(status, days, expected):
    due_date = None if days is None else TODAY + timedelta(days=days)
    assert digest.classify(status, due_date, TODAY) == expected


def test_each_person_only_gets_what_concerns_them(boss):
    ids = build_world(boss)
    result = digests_of(None)
    assert set(result) == {"e0002", "e0004"}  # T6（沒人負責、專案也沒有負責人）沒有收件人

    max_items = {i["title"]: i for i in result["e0004"]}
    assert list(max_items) == ["T1", "T8", "T3", "T4"]  # 逾期（依到期日）→ 卡關 → 3 天內
    assert max_items["T1"]["category"] == "overdue" and max_items["T1"]["days"] == 2
    assert max_items["T8"]["category"] == "overdue" and max_items["T8"]["blocked"] is True  # 逾期又卡關：一筆
    assert max_items["T3"]["category"] == "blocked" and max_items["T4"]["category"] == "soon"
    assert "T5" not in max_items and "T7" not in max_items  # 還早、已完成

    owner_items = {i["title"]: i for i in result["e0002"]}  # 專案 A 的負責人：自己的任務＋專案 A 裡別人的任務
    assert set(owner_items) == {"T1", "T8", "T2", "T9", "T3"}
    assert owner_items["T2"]["mine"] is True and owner_items["T1"]["mine"] is False
    assert [i["title"] for i in result["e0002"]][:2] == ["T1", "T8"]  # 逾期在最前面
    assert ids  # build_world 回傳各任務 id


def test_the_same_person_as_owner_and_project_owner_gets_each_task_once(boss):
    build_world(boss)
    titles = [i["title"] for i in digests_of(None)["e0002"]]
    assert len(titles) == len(set(titles))


def test_nobody_is_reminded_when_nothing_needs_attention(boss):
    boss.post("/api/changes", json={"ops": [op("role", "create", name="2D設計"), op("project", "upsert", id=uid(), data=project_data("專案A"))]})
    assert digests_of(None) == {}


# ---------------------------------------------------------------- 通知內容

def test_message_text(boss):
    build_world(boss)
    result = digests_of(None)

    title, message, target = digest.build(result["e0004"])
    assert title == "今日提醒：4 項任務需要注意（已逾期 2・卡關 1・3 天內到期 1）"
    lines = message.split("\n")
    assert lines[0] == "【已逾期】" and "T1（專案A）｜逾期 2 天" in lines[1] and "負責人" not in message  # 自己的任務不寫負責人
    assert "T8（專案A）｜逾期 1 天｜卡關" in message
    assert "【卡關】" in lines and any(line.startswith("• T3（專案A）｜卡關") for line in lines)
    assert "T4（專案B）｜2 天後到期（11/06）" in message
    assert target == "/?attention=1"

    _, owner_message, _ = digest.build(result["e0002"])
    assert "T1（專案A）｜逾期 2 天｜負責人：MAX" in owner_message  # 專案負責人看得到是誰負責
    assert "T9（專案A）｜今天到期｜負責人：未指派" in owner_message
    assert "T2（專案A）｜今天到期" in owner_message and "T2（專案A）｜今天到期｜負責人" not in owner_message


def test_a_single_item_links_straight_to_that_task(boss):
    ids = build_world(boss)
    boss.post("/api/changes", json={"ops": [op("task", "upsert", id=ids["T4"], data=task_data(project="專案B", title="T4", role="3D設計", owner="", due=due(9)))]})
    items = [i for i in digests_of(None)["e0004"]]
    assert len(items) == 3
    only = [i for i in items if i["title"] == "T3"]
    title, _, target = digest.build(only)
    assert target == f"/?task={ids['T3']}" and title.startswith("今日提醒：1 項任務")


def test_long_digests_are_cut_to_the_notification_limits(boss):
    boss.post("/api/changes", json={"ops": [op("role", "create", name="2D設計"), op("member", "upsert", id=uid(), data=member_data("阿花", "e0002", ["2D設計"])), op("project", "upsert", id=uid(), data=project_data("很長的專案名稱" * 5))]})
    many = [op("task", "upsert", id=uid(), data=task_data(project="很長的專案名稱" * 5, title=f"任務{n:03d}" + "很長的標題" * 12, owner="阿花", due=due(-(n % 20) - 1))) for n in range(80)]
    assert boss.post("/api/changes", json={"ops": many}).status_code == 200
    items = digests_of(None)["e0002"]
    assert len(items) == 80

    title, message, _ = digest.build(items)
    assert len(title) <= digest.TITLE_LIMIT and len(message) <= digest.MESSAGE_LIMIT
    shown = message.count("•")
    assert 0 < shown < 80 and message.endswith(f"…另有 {80 - shown} 項，請到系統查看")
    assert message.startswith("【已逾期】")  # 最緊急的先放


# ---------------------------------------------------------------- 排程與送出

def test_one_notification_per_recipient_at_the_reminder_time(boss, fake_iam, admin_db):
    build_world(boss)
    assert runner.tick(at(8, 30)) == "sent:2"

    assert {n["username"] for n in fake_iam.accepted} == {"e0002", "e0004"}
    sample = next(n for n in fake_iam.accepted if n["username"] == "e0004")
    assert sample["external_ref"] == "mk-reminder:2026-11-04:e0004"
    assert sample["category"] == "mk-reminder" and sample["action_type"] == "none" and sample["target_path"] == "/?attention=1"
    assert sample["client_id"] == "mk-dashboard" and sample["client_secret"] == "mk-test-client-secret"
    assert sample["title"].startswith("今日提醒：4 項") and "T1（專案A）" in sample["message"]
    assert runs(admin_db) == [(TODAY, "ok", 2, 2, 0)]
    assert [(d[0], d[1], d[2]) for d in deliveries(admin_db)] == [("e0002", "sent", 1), ("e0004", "sent", 1)]


def test_nothing_is_sent_before_the_time_or_on_weekends(boss, fake_iam, admin_db):
    build_world(boss)
    assert runner.tick(at(8, 29)) == "not-due"
    assert runner.tick(at(8, 30, date(2026, 11, 7))) == "not-due"  # 星期六
    assert runner.tick(at(9, 0, date(2026, 11, 8))) == "not-due"   # 星期日
    assert fake_iam.notifications == [] and runs(admin_db) == []


def test_a_day_is_only_ever_sent_once(boss, fake_iam):
    build_world(boss)
    runner.tick(at(8, 30))
    for minute in (31, 45):
        assert runner.tick(at(8, minute)) == "sent:0"
    assert runner.tick(at(11, 59)) == "sent:0"
    assert len(fake_iam.accepted) == 2


def test_a_late_start_catches_up_but_not_after_the_deadline(boss, fake_iam, admin_db):
    build_world(boss)
    assert runner.tick(at(9, 15)) == "sent:2"  # 服務 9:15 才起來：補送
    assert len(fake_iam.accepted) == 2

    assert runner.tick(at(12, 0, date(2026, 11, 5))) == "not-due"  # 隔天過了補送期限（12:00）才起來：今天不補
    assert len(runs(admin_db)) == 1


def test_a_temporary_iam_outage_is_retried_and_delivered_once(boss, fake_iam, admin_db):
    build_world(boss)
    fake_iam.notify_status = 503
    assert runner.tick(at(8, 30)) == "sent:0"
    assert runs(admin_db)[0][1] == "running"
    assert {(d[0], d[1], d[2]) for d in deliveries(admin_db)} == {("e0002", "pending", 1), ("e0004", "pending", 1)}
    assert all("中央 IAM" in d[3] for d in deliveries(admin_db))

    assert runner.tick(at(8, 33)) == "sent:0"  # 還沒到重試時間（5 分鐘後）
    assert len([n for n in fake_iam.notifications]) == 2

    fake_iam.notify_status = 200
    assert runner.tick(at(8, 36)) == "sent:2"
    assert runs(admin_db) == [(TODAY, "ok", 2, 2, 0)]
    assert len(fake_iam.accepted) == 2  # 每人只成功收到一則
    assert all(d[3] is None for d in deliveries(admin_db))


def test_retry_waits_longer_each_time(boss, fake_iam, admin_db):
    build_world(boss)
    fake_iam.notify_status = 500
    runner.tick(at(8, 30))   # 第 1 次失敗 → 5 分鐘後
    runner.tick(at(8, 36))   # 第 2 次失敗 → 10 分鐘後
    attempts = {d[0]: d[2] for d in deliveries(admin_db)}
    assert attempts == {"e0002": 2, "e0004": 2}
    runner.tick(at(8, 40))   # 還沒到 8:46
    assert {d[0]: d[2] for d in deliveries(admin_db)} == attempts
    runner.tick(at(8, 47))
    assert {d[0]: d[2] for d in deliveries(admin_db)} == {"e0002": 3, "e0004": 3}


def test_an_unknown_recipient_fails_immediately_and_others_still_get_theirs(boss, fake_iam, admin_db):
    build_world(boss)
    fake_iam.notify_status_by_user["e0004"] = 404
    assert runner.tick(at(8, 30)) == "sent:1"
    by_user = {d[0]: d for d in deliveries(admin_db)}
    assert by_user["e0002"][1] == "sent" and by_user["e0004"][1] == "failed"
    assert "找不到這位收件人" in by_user["e0004"][3] and by_user["e0004"][2] == 1
    assert runs(admin_db) == [(TODAY, "partial", 2, 1, 1)]
    runner.tick(at(8, 45))
    assert len([n for n in fake_iam.notifications if n["username"] == "e0004"]) == 1  # 重試也沒用，不再送


def test_a_rejected_credential_is_not_retried(boss, fake_iam, admin_db):
    build_world(boss)
    fake_iam.notify_status = 401
    runner.tick(at(8, 30))
    assert {d[1] for d in deliveries(admin_db)} == {"failed"} and "MK_DASHBOARD_IAM_CLIENT_SECRET" in deliveries(admin_db)[0][3]
    assert runs(admin_db) == [(TODAY, "failed", 2, 0, 2)]


def test_it_gives_up_at_the_deadline_and_says_so(boss, fake_iam, admin_db):
    build_world(boss)
    fake_iam.notify_status = 503
    for hour, minute in ((8, 30), (8, 36), (8, 47), (9, 5), (9, 30), (10, 0), (11, 0), (11, 59)):
        runner.tick(at(hour, minute))
    assert runs(admin_db)[0][1] == "running"
    runner.tick(at(12, 0))
    assert runs(admin_db) == [(TODAY, "failed", 2, 0, 2)]
    assert all(d[1] == "failed" and "超過補送期限（12:00）" in d[3] for d in deliveries(admin_db))


def test_leftovers_from_yesterday_are_closed_out_the_next_day(boss, fake_iam, admin_db):
    build_world(boss)
    fake_iam.notify_status = 503
    runner.tick(at(8, 30))  # 昨天一直沒送出去，服務也停了
    fake_iam.notify_status = 200
    runner.tick(at(8, 0, TODAY + timedelta(days=1)))
    assert runs(admin_db)[0] == (TODAY, "failed", 2, 0, 2)
    assert fake_iam.accepted == []  # 隔天不會補送昨天的內容


def test_a_quiet_day_finishes_cleanly_without_notifications(boss, fake_iam, admin_db):
    boss.post("/api/changes", json={"ops": [op("role", "create", name="2D設計")]})
    assert runner.tick(at(8, 30)) == "sent:0"
    assert runs(admin_db) == [(TODAY, "ok", 0, 0, 0)] and fake_iam.notifications == []


def test_disabled_or_unconfigured_sends_nothing(boss, fake_iam, admin_db, monkeypatch):
    build_world(boss)
    monkeypatch.setattr(config, "reminders_enabled", False)
    assert runner.tick(at(8, 30)) == "disabled"
    monkeypatch.setattr(config, "reminders_enabled", True)
    monkeypatch.setattr(config, "oauth_client_secret", "")
    assert runner.tick(at(8, 30)) == "not-configured"
    assert fake_iam.notifications == [] and runs(admin_db) == []


def test_two_instances_claiming_the_same_day_do_not_duplicate(boss, fake_iam, admin_db):
    from backend.database import cursor, transaction

    build_world(boss)
    for _ in range(2):  # 兩個實例幾乎同時領取
        with transaction() as conn:
            runner._claim_and_prepare(cursor(conn), TODAY, at(8, 30))
    assert len(runs(admin_db)) == 1 and len(deliveries(admin_db)) == 2
    runner.tick(at(8, 30))
    assert len(fake_iam.accepted) == 2


def test_configured_days_and_times_are_respected(boss, fake_iam, monkeypatch):
    from datetime import time

    build_world(boss)
    monkeypatch.setattr(config, "reminder_time", time(9, 0))
    monkeypatch.setattr(config, "reminder_days", frozenset({3}))  # 只有星期三
    assert runner.tick(at(8, 59)) == "not-due"
    assert runner.tick(at(9, 0)) == "sent:2"


def test_old_reminder_history_is_cleaned_up(boss, fake_iam, admin_db):
    build_world(boss)
    runner.tick(at(8, 30))
    cur = admin_db.cursor()
    cur.execute("INSERT INTO mk_dashboard_test.reminder_runs(run_date, status) VALUES (current_date - 120, 'ok')")
    cur.execute("INSERT INTO mk_dashboard_test.reminder_deliveries(run_date, username, task_count, title, message, target_path, status) VALUES (current_date - 120, 'x', 1, 't', 'm', '/', 'sent')")
    assert maintenance.run_once() == 0
    cur.execute("SELECT count(*) FROM mk_dashboard_test.reminder_runs WHERE run_date = current_date - 120")
    assert cur.fetchone() == (0,)
    cur.execute("SELECT count(*) FROM mk_dashboard_test.reminder_deliveries WHERE run_date = current_date - 120")
    assert cur.fetchone() == (0,)  # 送達紀錄跟著一起清掉
    assert len(runs(admin_db)) == 1  # 今天的還在


# ---------------------------------------------------------------- 主管的後台

@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(runner, "local_now", lambda: at(7, 0))
    monkeypatch.setattr(reminder_admin, "local_now", lambda: at(7, 0))


def test_reminder_admin_api_is_admin_only(boss):
    user = make_client("e0002", [USER])
    for method, path in (("get", "/api/admin/reminders"), ("post", "/api/admin/reminders/preview"), ("post", "/api/admin/reminders/test")):
        assert getattr(user, method)(path).status_code == 403
    assert getattr(boss, "get")("/api/admin/reminders").status_code == 200


def test_status_shows_settings_and_the_last_run(boss, fake_iam, frozen):
    build_world(boss)
    before = boss.get("/api/admin/reminders").json()
    assert before == {"enabled": True, "configured": True, "time": "08:30", "catchupUntil": "12:00", "days": [1, 2, 3, 4, 5], "last": None}

    fake_iam.notify_status_by_user["e0004"] = 404
    runner.tick(at(8, 30))
    last = boss.get("/api/admin/reminders").json()["last"]
    assert (last["date"], last["status"], last["recipients"], last["sent"], last["failed"]) == ("2026-11-04", "partial", 2, 1, 1)
    assert last["failures"] == [{"username": "e0004", "name": "Maxine", "error": "中央 IAM 找不到這位收件人（帳號不存在或已停用）"}]


def test_preview_shows_who_would_get_what_without_sending(boss, fake_iam, frozen):
    build_world(boss)
    result = boss.post("/api/admin/reminders/preview").json()
    assert result["date"] == "2026-11-04"
    by_user = {r["username"]: r for r in result["recipients"]}
    assert set(by_user) == {"e0002", "e0004"} and by_user["e0004"]["name"] == "Maxine" and by_user["e0004"]["count"] == 4
    assert by_user["e0004"]["counts"] == {"overdue": 2, "blocked": 1, "soon": 1}
    assert "【已逾期】" in by_user["e0004"]["message"] and by_user["e0002"]["targetPath"] == "/?attention=1"
    assert fake_iam.notifications == []  # 預覽不寄出


def test_test_notification_goes_to_the_admin_only(boss, fake_iam, frozen):
    build_world(boss)
    quiet = boss.post("/api/admin/reminders/test")
    assert quiet.status_code == 200 and quiet.json() == {"ok": True, "sentTo": "boss", "hadItems": False}
    sent = fake_iam.accepted[0]
    assert sent["username"] == "boss" and sent["title"].startswith("（測試）") and sent["external_ref"].startswith("mk-reminder-test:boss:")

    owner = make_client("e0002", [USER])
    assert owner.post("/api/admin/reminders/test").status_code == 403  # 一般成員不能用
    admin_with_items = make_client("e0004", ["MK_Dashboard:admin"])
    result = admin_with_items.post("/api/admin/reminders/test").json()
    assert result["hadItems"] is True
    assert fake_iam.accepted[-1]["message"].startswith("這是測試通知，內容是你今天實際會收到的提醒。\n【已逾期】")


def test_test_notification_failures_are_explained(boss, fake_iam, frozen, monkeypatch):
    fake_iam.notify_status = 503
    failed = boss.post("/api/admin/reminders/test")
    assert failed.status_code == 502 and "測試通知送不出去" in failed.json()["detail"]
    monkeypatch.setattr(config, "oauth_client_secret", "")
    assert boss.post("/api/admin/reminders/test").status_code == 503
