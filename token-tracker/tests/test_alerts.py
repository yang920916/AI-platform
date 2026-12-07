"""額度提醒：80%、95%、重設週期、關閉提醒、授權失效、久未回報、中央 IAM 故障。"""

import time

from backend import alerts, maintenance
from backend.config import config

from .conftest import db_exec, db_one, link, ok_report, send_report


def refs(fake_iam):
    return [n["external_ref"] for n in fake_iam.accepted]


def test_crossing_80_then_95_sends_one_notification_each(alice, fake_iam):
    _, token = link(alice, "codex", "Codex 主帳號")
    send_report(token, ok_report(five=70))
    assert fake_iam.accepted == []

    send_report(token, ok_report(five=82))
    assert len(fake_iam.accepted) == 1
    note = fake_iam.accepted[0]
    assert note["username"] == "alice" and note["category"] == "token-tracker"
    assert "已用 80%" in note["title"] and "Codex 主帳號" in note["title"] and "5 小時" in note["title"]
    assert "82%" in note["message"] and "18%" in note["message"]
    assert note["client_id"] == "token-tracker" and note["action_type"] == "none"

    send_report(token, ok_report(five=83))  # 同一個門檻不再通知
    send_report(token, ok_report(five=90))
    assert len(fake_iam.accepted) == 1

    send_report(token, ok_report(five=96))
    assert len(fake_iam.accepted) == 2 and "已用 95%" in fake_iam.accepted[1]["title"]
    send_report(token, ok_report(five=99))
    assert len(fake_iam.accepted) == 2


def test_jumping_past_both_thresholds_sends_only_the_highest(alice, fake_iam):
    _, token = link(alice)
    send_report(token, ok_report(five=10))
    send_report(token, ok_report(five=97))
    assert len(fake_iam.accepted) == 1 and "已用 95%" in fake_iam.accepted[0]["title"]


def test_weekly_and_five_hour_are_tracked_separately(alice, fake_iam):
    _, token = link(alice)
    send_report(token, ok_report(five=85, weekly=85))
    titles = sorted(n["title"] for n in fake_iam.accepted)
    assert len(titles) == 2 and any("5 小時" in t for t in titles) and any("每週" in t for t in titles)


def test_new_reset_period_alerts_again(alice, fake_iam):
    _, token = link(alice)
    now = int(time.time())
    send_report(token, ok_report(five=85, five_reset=now + 3600))
    assert len(fake_iam.accepted) == 1
    # 重設後進入下一個 5 小時視窗，又用到 85%
    send_report(token, ok_report(five=85, five_reset=now + 3600 + 5 * 3600))
    assert len(fake_iam.accepted) == 2
    # 同一個新週期裡不再重複
    send_report(token, ok_report(five=88, five_reset=now + 3600 + 5 * 3600))
    assert len(fake_iam.accepted) == 2


def test_dropping_below_the_lowest_threshold_rearms_the_alert(alice, fake_iam):
    _, token = link(alice)
    send_report(token, ok_report(five=85))
    send_report(token, ok_report(five=20))
    send_report(token, ok_report(five=85))
    assert len(fake_iam.accepted) == 2


def test_small_reset_time_jitter_is_not_a_new_period(alice, fake_iam):
    _, token = link(alice)
    now = int(time.time())
    send_report(token, ok_report(five=85, five_reset=now + 3600))
    send_report(token, ok_report(five=86, five_reset=now + 3600 + 2))
    send_report(token, ok_report(five=87, five_reset=now + 3600 + 90))
    assert len(fake_iam.accepted) == 1


def test_notification_is_idempotent_by_external_ref(alice, fake_iam):
    _, token = link(alice)
    send_report(token, ok_report(five=85, five_reset=1_900_000_000))
    ref = refs(fake_iam)[0]
    assert ref.startswith("tt-alert:") and ref.endswith(":five_hour:80:1900000000")


def test_iam_outage_does_not_break_reporting_and_alert_is_sent_later(alice, fake_iam):
    account_id, token = link(alice)
    fake_iam.notify_status = 503
    assert send_report(token, ok_report(five=85)).status_code == 200  # 回報本身不受影響
    assert fake_iam.accepted == [] and len(fake_iam.notifications) == 1
    assert db_one_state(account_id) is None  # 沒送成功就不能標記「已通知」

    fake_iam.notify_status = 200
    send_report(token, ok_report(five=86))
    assert len(fake_iam.accepted) == 1
    send_report(token, ok_report(five=87))
    assert len(fake_iam.accepted) == 1  # 補送成功後不再重複


def db_one_state(account_id):
    from backend import database

    return database.fetch_one("SELECT level FROM alert_state WHERE account_id = %s AND window_id = 'five_hour'", (account_id,))


def test_rejected_notification_is_not_retried_forever(alice, fake_iam):
    account_id, token = link(alice)
    fake_iam.notify_status = 404  # 對方明確說找不到收件人，重試沒用
    send_report(token, ok_report(five=85))
    send_report(token, ok_report(five=86))
    assert len(fake_iam.notifications) == 1


def test_alerts_off_means_nothing_is_sent_and_nothing_is_backfilled(alice, fake_iam):
    _, token = link(alice)
    alice.put("/api/preferences", json={"alerts_enabled": False})
    send_report(token, ok_report(five=85))
    assert fake_iam.notifications == []
    alice.put("/api/preferences", json={"alerts_enabled": True})
    send_report(token, ok_report(five=86))
    assert fake_iam.notifications == []  # 關閉期間已處理過的，重新開啟後不補送
    send_report(token, ok_report(five=96))
    assert len(fake_iam.accepted) == 1 and "95%" in fake_iam.accepted[0]["title"]


def test_alerts_go_only_to_the_owner(alice, bob, fake_iam):
    _, a = link(alice)
    _, b = link(bob)
    send_report(a, ok_report(five=85))
    assert [n["username"] for n in fake_iam.accepted] == ["alice"]
    bob_note_count = len(fake_iam.accepted)
    send_report(b, ok_report(five=10, identity="c" * 16))
    assert len(fake_iam.accepted) == bob_note_count


def test_without_iam_credentials_nothing_is_sent_and_reporting_still_works(alice, fake_iam, monkeypatch):
    monkeypatch.setattr(config, "oauth_client_secret", "")
    _, token = link(alice)
    assert send_report(token, ok_report(five=99)).status_code == 200
    assert fake_iam.notifications == []


def test_auth_failure_notifies_once_and_is_audited_once(alice, boss, fake_iam):
    account_id, token = link(alice, "claude", "Claude 個人")
    send_report(token, ok_report())
    failed = {"status": "auth_failed", "message": "授權已失效，請重新登入"}
    send_report(token, failed)
    send_report(token, failed)
    send_report(token, failed)
    assert len(fake_iam.accepted) == 1
    note = fake_iam.accepted[0]
    assert "授權已失效" in note["title"] and "Claude 個人" in note["message"] and note["username"] == "alice"
    entries = [e for e in boss.get("/api/admin/audit").json()["entries"] if e["action"] == "auth_failed"]
    assert len(entries) == 1

    # 恢復之後再次失效，是新的一段，會再通知一次
    send_report(token, ok_report())
    send_report(token, failed)
    assert len(fake_iam.accepted) == 2
    assert len([e for e in boss.get("/api/admin/audit").json()["entries"] if e["action"] == "auth_failed"]) == 2


def test_transient_errors_do_not_notify(alice, fake_iam):
    _, token = link(alice)
    send_report(token, ok_report())
    for _ in range(3):
        send_report(token, {"status": "error", "message": "連不上供應商"})
    assert fake_iam.notifications == []


def test_silent_agent_is_reported_once_after_the_threshold(alice, fake_iam, admin_db):
    account_id, token = link(alice, "codex", "Codex 主帳號")
    send_report(token, ok_report())
    assert maintenance.alert_silent_accounts() == 0  # 剛回報過

    db_exec(admin_db, "UPDATE snapshots SET reported_at = now() - interval '25 hours' WHERE account_id = %s", (account_id,))
    assert maintenance.alert_silent_accounts() == 1
    assert len(fake_iam.accepted) == 1 and "久未回報" in fake_iam.accepted[0]["title"]
    assert maintenance.alert_silent_accounts() == 0  # 同一段只通知一次
    assert len(fake_iam.accepted) == 1

    send_report(token, ok_report())  # 恢復回報後，下次久未回報會再通知
    db_exec(admin_db, "UPDATE snapshots SET reported_at = now() - interval '30 hours' WHERE account_id = %s", (account_id,))
    assert maintenance.alert_silent_accounts() == 1


def test_account_that_never_reported_is_not_called_silent(alice, fake_iam):
    link(alice)
    assert maintenance.alert_silent_accounts() == 0


def test_target_level_uses_configured_thresholds():
    assert [alerts.target_level(x) for x in (0, 79.9, 80, 94.9, 95, 100)] == [0, 0, 80, 80, 95, 95]
