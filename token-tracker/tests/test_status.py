"""狀態判斷的純函式（不碰資料庫）。"""

from datetime import datetime, timedelta, timezone

from backend import status

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def row(**overrides):
    base = {
        "id": "00000000-0000-0000-0000-000000000001", "provider": "codex", "display_name": "x", "owner_username": "a", "owner_name": "",
        "plan": None, "account_hint": None, "created_at": NOW,
        "reported_at": NOW, "last_ok_at": NOW, "report_status": "ok", "report_message": None,
        "five_hour_used_percent": 40, "five_hour_resets_at": NOW + timedelta(hours=2),
        "weekly_used_percent": 10, "weekly_resets_at": NOW + timedelta(days=3),
    }
    base.update(overrides)
    return base


def test_live_within_the_window():
    assert status.account_status(row(), NOW.timestamp() + 60) == ("live", "")


def test_stale_after_the_live_window():
    state, message = status.account_status(row(), NOW.timestamp() + 3 * 3600)
    assert state == "stale" and "3 小時" in message


def test_stale_when_last_report_failed_but_there_are_old_numbers():
    state, message = status.account_status(row(report_status="auth_failed", report_message="授權已失效"), NOW.timestamp() + 30)
    assert (state, message) == ("stale", "授權已失效")


def test_unavailable_when_never_succeeded():
    state, _ = status.account_status(row(last_ok_at=None, report_status="error", report_message="壞了"), NOW.timestamp())
    assert state == "unavailable"


def test_pending_without_any_report():
    assert status.account_status(row(reported_at=None, last_ok_at=None, report_status=None), NOW.timestamp())[0] == "pending"


def test_window_view_rolled_over_and_remaining():
    live = status.window_view(36.5, NOW + timedelta(hours=1), NOW.timestamp())
    assert live["used_percent"] == 36.5 and live["remaining_percent"] == 63.5 and not live["rolled_over"]
    gone = status.window_view(36.5, NOW - timedelta(seconds=1), NOW.timestamp())
    assert gone["rolled_over"] and gone["used_percent"] is None and gone["last_used_percent"] == 36.5
    assert status.window_view(None, None, NOW.timestamp()) is None


def test_min_remaining_ignores_missing_and_rolled_windows():
    view = status.account_view(row(five_hour_resets_at=NOW - timedelta(minutes=1)), NOW.timestamp())
    assert view["min_remaining_percent"] == 90.0  # 已重設的 5 小時不算，只看每週
    assert status.account_view(row(five_hour_used_percent=None, weekly_used_percent=None), NOW.timestamp())["min_remaining_percent"] is None


def test_humanize():
    assert [status.humanize_seconds(s) for s in (0, 60, 150, 3600, 7200, 90000, 400000)] == [
        "不到 2 分鐘", "不到 2 分鐘", "2 分鐘", "60 分鐘", "2 小時", "25 小時", "4 天",
    ]
