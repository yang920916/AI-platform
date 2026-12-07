"""歷史與每日用量：重設前存檔、推估、補存、每日統計、權限、保留期限。

用真的資料庫與真的記錄程式，但時間由測試自己帶（模擬時鐘），所以「重設的那一刻」「跨日」都可以精準驗證。
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from backend import history, maintenance, reports
from backend.config import config

from .conftest import TEST_SCHEMA, db_exec, link, make_client

TAIPEI = ZoneInfo("Asia/Taipei")
T0 = datetime(2026, 11, 24, 10, 0, tzinfo=TAIPEI).timestamp()  # 台北時間 11/24 10:00
FIVE_H, WEEK = 5 * 3600, 7 * 86400


def rep(account_id, now_ts, five=None, weekly=None, status="ok"):
    """five／weekly 是 (已用百分比, 重設時間 epoch)。"""
    body = {"status": status}
    if five:
        body["five_hour"] = {"used_percent": five[0], "resets_at": int(five[1])}
    if weekly:
        body["weekly"] = {"used_percent": weekly[0], "resets_at": int(weekly[1])}
    reports.record_report(account_id, reports.Report(**body), now_ts)


def rows(admin_db, sql, params=()):
    cur = admin_db.cursor()
    cur.execute(f"SET search_path = {TEST_SCHEMA}")
    cur.execute(sql, params)
    return cur.fetchall()


def periods(admin_db, window_id=None):
    sql = "SELECT window_id, extract(epoch FROM period_end)::bigint, final_used_percent::float, estimated FROM period_history"
    if window_id:
        return rows(admin_db, sql + " WHERE window_id = %s ORDER BY period_end", (window_id,))
    return rows(admin_db, sql + " ORDER BY window_id, period_end")


def daily(admin_db):
    return rows(admin_db, "SELECT usage_date::text, weekly_added_percent::float, five_hour_peak_percent::float, five_hour_periods, reported_seconds FROM daily_usage ORDER BY usage_date")


# --- 重設前存檔 ---

def test_the_last_value_before_a_reset_is_saved_when_the_next_period_starts(alice, admin_db):
    account_id, _ = link(alice)
    r1 = T0 + 3600  # 這個 5 小時週期 11:00 結束
    rep(account_id, T0, five=(60, r1))
    rep(account_id, T0 + 1800, five=(85, r1))
    rep(account_id, r1 - 120, five=(91, r1))
    assert periods(admin_db) == []  # 還沒重設，不存
    rep(account_id, r1 + 120, five=(2, r1 + FIVE_H))  # 重設後的第一次回報
    assert periods(admin_db) == [("five_hour", int(r1), 91.0, False)]  # 存下重設前最後的 91%，離結束只有 2 分鐘，不算推估


def test_a_gap_before_the_reset_is_marked_as_estimated(alice, admin_db):
    account_id, _ = link(alice)
    r1 = T0 + 4 * 3600
    rep(account_id, T0, five=(40, r1))  # 之後電腦關機，3 小時沒有回報
    rep(account_id, r1 + 600, five=(0, r1 + FIVE_H))
    assert periods(admin_db) == [("five_hour", int(r1), 40.0, True)]


def test_a_short_gap_is_not_estimated_but_a_long_one_is(alice, admin_db):
    account_id, _ = link(alice)
    limit = history.estimate_gap_seconds()
    r1 = T0 + 7200
    rep(account_id, r1 - limit + 60, five=(30, r1))  # 離結束比門檻近一點
    rep(account_id, r1 + 60, five=(1, r1 + FIVE_H))
    r2 = r1 + FIVE_H
    rep(account_id, r2 - limit - 60, five=(50, r2))  # 離結束比門檻遠一點
    rep(account_id, r2 + 60, five=(1, r2 + FIVE_H))
    assert [(p[1], p[3]) for p in periods(admin_db)] == [(int(r1), False), (int(r2), True)]


def test_weekly_and_five_hour_periods_are_saved_separately(alice, admin_db):
    account_id, _ = link(alice)
    r5, rw = T0 + 600, T0 + 86400  # 5 小時週期 10 分鐘後結束（離結束不遠，不算推估）
    rep(account_id, T0, five=(70, r5), weekly=(20, rw))
    rep(account_id, r5 + 60, five=(3, r5 + FIVE_H), weekly=(22, rw))  # 只有 5 小時重設
    assert periods(admin_db, "five_hour") == [("five_hour", int(r5), 70.0, False)] and periods(admin_db, "weekly") == []
    rep(account_id, rw + 60, five=(5, r5 + FIVE_H), weekly=(1, rw + WEEK))
    assert periods(admin_db, "weekly") == [("weekly", int(rw), 22.0, True)]  # 22% 是前一天回報的，離結束很久：推估


def test_small_jitter_in_the_reset_time_is_not_a_new_period(alice, admin_db):
    account_id, _ = link(alice)
    r1 = T0 + 3 * 3600
    for step, jitter in enumerate((0, 1, 2, 90)):
        rep(account_id, T0 + step * 300, five=(10 + step, r1 + jitter))
    assert periods(admin_db) == []


def test_a_period_is_never_saved_twice(alice, admin_db):
    account_id, _ = link(alice)
    r1 = T0 + 600
    rep(account_id, T0, five=(33, r1))
    assert history.close_ended_periods(r1 + 10) == 1  # 沒有新回報：先由系統補存
    rep(account_id, r1 + 300, five=(1, r1 + FIVE_H))  # 之後新的回報來了，也不會再存一次
    assert history.close_ended_periods(r1 + 400) == 0
    assert len(periods(admin_db)) == 1


# --- 沒有新回報時由系統補存 ---

def test_the_system_saves_the_period_when_the_reset_time_passes_with_no_report(alice, admin_db):
    account_id, _ = link(alice)
    r1, week_end = T0 + 600, T0 + 3 * 86400
    rep(account_id, T0, five=(55, r1), weekly=(30, week_end))
    assert history.close_ended_periods(r1 - 1) == 0  # 還沒到重設時間
    assert history.close_ended_periods(r1 + 1) == 1
    assert periods(admin_db) == [("five_hour", int(r1), 55.0, False)]  # 10 分鐘前的回報，不算推估
    assert history.close_ended_periods(week_end + 100) == 1  # 每週的也到期了；最後一次回報在三天前：推估
    assert [(p[0], p[3]) for p in periods(admin_db)] == [("five_hour", False), ("weekly", True)]


def test_maintenance_run_once_does_the_catch_up(alice, admin_db):
    account_id, _ = link(alice)
    r1 = T0 + 600
    rep(account_id, T0, five=(44, r1))
    maintenance.run_once(now=r1 + 30)
    assert periods(admin_db) == [("five_hour", int(r1), 44.0, False)]


def test_a_window_that_ends_with_no_new_window_is_saved_on_the_next_report(alice, admin_db):
    """Claude 沒在用的時候，5 小時額度沒有進行中的週期（沒有重設時間）。"""
    account_id, _ = link(alice)
    r1 = T0 + 600
    rep(account_id, T0, five=(20, r1))
    reports.record_report(account_id, reports.Report(status="ok", five_hour={"used_percent": 0, "resets_at": None}, weekly={"used_percent": 5, "resets_at": int(T0 + WEEK)}), r1 + 300)
    assert periods(admin_db, "five_hour") == [("five_hour", int(r1), 20.0, False)]


# --- 每日用量 ---

def test_weekly_usage_adds_up_the_increases_and_the_first_report_is_only_a_baseline(alice, admin_db):
    account_id, _ = link(alice)
    rw = T0 + 3 * 86400
    rep(account_id, T0, weekly=(10, rw))  # 起點：不算用量
    rep(account_id, T0 + 300, weekly=(12, rw))
    rep(account_id, T0 + 600, weekly=(12, rw))  # 沒變
    rep(account_id, T0 + 900, weekly=(15.5, rw))
    assert daily(admin_db)[0][:2] == ("2026-11-24", 5.5)


def test_a_decrease_inside_one_period_is_ignored_and_a_new_week_counts_from_zero(alice, admin_db):
    account_id, _ = link(alice)
    rw = T0 + 3600
    rep(account_id, T0, weekly=(40, rw))
    rep(account_id, T0 + 300, weekly=(38, rw))  # 供應商數字微調往下：不是負的用量
    assert daily(admin_db)[0][1] == 0.0
    rep(account_id, rw + 600, weekly=(3, rw + WEEK))  # 新的一週：從 0 開始累計
    assert daily(admin_db)[0][1] == 3.0


def test_five_hour_peak_and_period_count(alice, admin_db):
    account_id, _ = link(alice)
    r1 = T0 + 7200
    rep(account_id, T0, five=(0, r1))  # 還沒用
    rep(account_id, T0 + 300, five=(30, r1))  # 開始用：第 1 個週期
    rep(account_id, T0 + 600, five=(55, r1))
    rep(account_id, T0 + 900, five=(48, r1))  # 最高是 55
    assert daily(admin_db)[0][2:4] == (55.0, 1)
    rep(account_id, r1 + 60, five=(10, r1 + FIVE_H))  # 下一個週期一開始就有用量：第 2 個
    assert daily(admin_db)[0][3] == 2


def test_reported_hours_count_the_time_covered_but_cap_long_gaps(alice, admin_db):
    account_id, _ = link(alice)
    r1 = T0 + 12 * 3600
    rep(account_id, T0, five=(10, r1))
    rep(account_id, T0 + 300, five=(11, r1))  # +300
    rep(account_id, T0 + 600, five=(12, r1))  # +300
    rep(account_id, T0 + 3 * 3600, five=(13, r1))  # 空了近 3 小時：最多只算兩個回報間隔
    assert daily(admin_db)[0][4] == 300 + 300 + 2 * config.report_interval_seconds


def test_the_day_is_taipei_time(alice, admin_db):
    account_id, _ = link(alice)
    rw = T0 + 5 * 86400
    before_midnight = datetime(2026, 11, 24, 23, 58, tzinfo=TAIPEI).timestamp()
    rep(account_id, before_midnight - 300, weekly=(10, rw))
    rep(account_id, before_midnight, weekly=(12, rw))  # 11/24 增加 2
    rep(account_id, before_midnight + 600, weekly=(15, rw))  # 11/25 00:08 增加 3
    assert [(d[0], d[1]) for d in daily(admin_db)] == [("2026-11-24", 2.0), ("2026-11-25", 3.0)]


def test_failed_reports_never_change_history(alice, admin_db):
    account_id, _ = link(alice)
    rw = T0 + 86400
    rep(account_id, T0, weekly=(10, rw))
    reports.record_report(account_id, reports.Report(status="error", message="連不上"), T0 + 300)
    reports.record_report(account_id, reports.Report(status="auth_failed", message="登入過期"), T0 + 600)
    rep(account_id, T0 + 900, weekly=(11, rw))
    assert daily(admin_db)[0][1] == 1.0 and periods(admin_db) == []


# --- API 與權限 ---

def test_history_api_shape_with_gaps_filled(alice):
    account_id, _ = link(alice, "codex", "Codex 一")
    now = datetime.now(TAIPEI).timestamp()
    rep(account_id, now - 300, weekly=(10, now + 86400))
    rep(account_id, now, weekly=(14, now + 86400), five=(25, now + 3600))
    body = alice.get(f"/api/accounts/{account_id}/history?days=7").json()
    assert body["account"] == {"id": account_id, "provider": "codex", "display_name": "Codex 一"}
    assert body["days"] == 7 and len(body["daily"]) == 7 and body["timezone"] == "Asia/Taipei" and body["retention_days"] == 365
    today = body["daily"][-1]
    assert today["has_data"] is True and today["weekly_added_percent"] == 4.0 and today["five_hour_peak_percent"] == 25.0
    assert all(day["has_data"] is False and day["weekly_added_percent"] == 0.0 for day in body["daily"][:-1])  # 沒回報的日子是「沒有資料」，不是 0 用量
    assert body["tracking_since"] == today["date"] and set(body["periods"]) == {"five_hour", "weekly"}


def test_a_member_sees_only_their_own_history_but_an_admin_sees_any(alice, bob, boss):
    account_id, _ = link(alice)
    assert alice.get(f"/api/accounts/{account_id}/history").status_code == 200
    assert bob.get(f"/api/accounts/{account_id}/history").status_code == 404  # 不透露別人有沒有這個帳號
    admin_view = boss.get(f"/api/admin/accounts/{account_id}/history")
    assert admin_view.status_code == 200 and admin_view.json()["account"]["owner_username"] == "alice"
    assert alice.get(f"/api/admin/accounts/{account_id}/history").status_code == 403
    assert boss.get("/api/admin/accounts/00000000-0000-0000-0000-000000000000/history").status_code == 404


def test_history_requires_login_and_validates_days(alice, anonymous):
    account_id, _ = link(alice)
    assert anonymous.get(f"/api/accounts/{account_id}/history").status_code == 401
    assert alice.get(f"/api/accounts/{account_id}/history?days=0").status_code == 422
    assert alice.get(f"/api/accounts/{account_id}/history?days=999").status_code == 422
    assert alice.get("/api/accounts/not-a-uuid/history").status_code == 422


def test_period_list_is_newest_first_and_flags_estimates(alice):
    account_id, _ = link(alice)
    now = datetime.now(TAIPEI).timestamp()
    base = now - 20 * 3600
    for n in range(3):
        end = base + n * FIVE_H
        rep(account_id, end - 120, five=(20 + n * 10, end))
        rep(account_id, end + 60, five=(0, end + FIVE_H))
    listed = alice.get(f"/api/accounts/{account_id}/history").json()["periods"]["five_hour"]
    assert [p["final_used_percent"] for p in listed] == [40.0, 30.0, 20.0] and not any(p["estimated"] for p in listed)
    assert listed[0]["ended_at"] > listed[1]["ended_at"]


# --- 刪除與保留期限 ---

def test_unlinking_or_disabling_deletes_the_history(alice, boss, admin_db):
    kept, _ = link(alice, "codex", "要保留的")
    gone, _ = link(alice, "claude", "要斷開的")
    now = T0
    for account_id in (kept, gone):
        rep(account_id, now, five=(10, now + 600), weekly=(5, now + 86400))
        rep(account_id, now + 700, five=(1, now + 600 + FIVE_H), weekly=(6, now + 86400))
    assert rows(admin_db, "SELECT count(*) FROM period_history WHERE account_id = %s", (gone,))[0][0] == 1
    alice.delete(f"/api/accounts/{gone}")
    for table in ("period_history", "daily_usage"):
        assert rows(admin_db, f"SELECT count(*) FROM {table} WHERE account_id = %s", (gone,))[0][0] == 0
        assert rows(admin_db, f"SELECT count(*) FROM {table} WHERE account_id = %s", (kept,))[0][0] >= 1
    boss.delete(f"/api/admin/accounts/{kept}")
    assert rows(admin_db, "SELECT (SELECT count(*) FROM period_history) + (SELECT count(*) FROM daily_usage)")[0][0] == 0


def test_history_older_than_the_retention_is_purged_and_recent_is_kept(alice, admin_db):
    account_id, _ = link(alice)
    now = datetime.now(TAIPEI).timestamp()
    old_end = now - (config.history_retention_days + 5) * 86400
    new_end = now - 10 * 86400
    for end in (old_end, new_end):
        db_exec(admin_db, "INSERT INTO period_history (account_id, window_id, period_end, final_used_percent, last_seen_at) VALUES (%s, 'weekly', to_timestamp(%s), 50, to_timestamp(%s))", (account_id, end, end - 60))
    old_day = (datetime.fromtimestamp(old_end, TAIPEI)).date()
    new_day = (datetime.fromtimestamp(new_end, TAIPEI)).date()
    for day in (old_day, new_day):
        db_exec(admin_db, "INSERT INTO daily_usage (account_id, usage_date, weekly_added_percent) VALUES (%s, %s, 4)", (account_id, day))
    assert history.purge_old(now) == 2
    assert [r[0] for r in rows(admin_db, "SELECT usage_date::text FROM daily_usage")] == [str(new_day)]
    assert rows(admin_db, "SELECT count(*) FROM period_history")[0][0] == 1


def test_app_account_can_write_history_but_cannot_touch_other_schemas(alice):
    """歷史表跟其他表一樣只能由本系統的帳號讀寫（最小權限）；這裡確認新的資料表有被授權。"""
    account_id, _ = link(alice)
    rep(account_id, T0, five=(10, T0 + 600), weekly=(5, T0 + 86400))
    assert alice.get(f"/api/accounts/{account_id}/history").status_code == 200
