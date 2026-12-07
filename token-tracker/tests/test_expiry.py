"""登入到期的處理（V1-S3-07）：閒置自然到期不打擾，超過期限沒恢復才通知；真的失效仍然立刻通知。"""

import pytest

from backend import maintenance
from backend.config import config

from .conftest import account_card, db_exec, link, ok_report, send_report

IDLE = {"status": "auth_failed", "renewable": True, "message": "Claude 的登入已過期（閒置一陣子的正常現象）。請用該帳號的 Claude Code 實際送出一則訊息"}
REVOKED = {"status": "auth_failed", "message": "Claude 的登入已結束，請重新登入"}


def stale_for(admin_db, account_id, hours):
    db_exec(admin_db, "UPDATE snapshots SET last_ok_at = now() - make_interval(hours => %s) WHERE account_id = %s", (hours, account_id))


def test_idle_expiry_is_shown_on_the_card_but_does_not_alert_or_audit(alice, boss, fake_iam):
    account_id, token = link(alice, "claude", "Claude 個人")
    send_report(token, ok_report(five=40))
    assert send_report(token, IDLE).status_code == 200
    card = account_card(alice, account_id)
    assert card["status"] == "stale" and "已過期" in card["message"] and card["windows"]["five_hour"]["used_percent"] == 40.0  # 仍顯示上一次的數字當參考
    assert fake_iam.notifications == []
    assert [e for e in boss.get("/api/admin/audit").json()["entries"] if e["action"] == "auth_failed"] == []


def test_real_revocation_still_alerts_immediately(alice, boss, fake_iam):
    _, token = link(alice, "claude", "Claude 個人")
    send_report(token, ok_report())
    send_report(token, REVOKED)
    assert len(fake_iam.accepted) == 1 and "授權已失效" in fake_iam.accepted[0]["title"]
    assert len([e for e in boss.get("/api/admin/audit").json()["entries"] if e["action"] == "auth_failed"]) == 1


def test_an_idle_expiry_that_does_not_recover_in_24_hours_alerts_once(alice, fake_iam, admin_db):
    account_id, token = link(alice, "claude", "Claude 個人")
    send_report(token, ok_report())
    send_report(token, IDLE)
    assert maintenance.alert_stuck_accounts() == 0  # 才剛過期
    stale_for(admin_db, account_id, 25)
    assert maintenance.alert_stuck_accounts() == 1
    note = fake_iam.accepted[0]
    assert note["username"] == "alice" and "超過 24 小時沒有讀到額度" in note["title"] and "Claude 個人" in note["title"] and "已過期" in note["message"]
    assert maintenance.alert_stuck_accounts() == 0  # 同一段只通知一次
    send_report(token, ok_report())  # 使用者用了一次 Claude Code，恢復
    send_report(token, IDLE)
    stale_for(admin_db, account_id, 30)
    assert maintenance.alert_stuck_accounts() == 1  # 新的一段，會再通知


def test_recovering_before_the_deadline_never_alerts(alice, fake_iam, admin_db):
    account_id, token = link(alice, "claude", "Claude 個人")
    send_report(token, ok_report())
    send_report(token, IDLE)
    stale_for(admin_db, account_id, 10)
    assert maintenance.alert_stuck_accounts() == 0
    send_report(token, ok_report())
    assert maintenance.alert_stuck_accounts() == 0 and fake_iam.notifications == []


def test_other_failures_that_last_too_long_are_alerted_too(alice, fake_iam, admin_db):
    account_id, token = link(alice)
    send_report(token, ok_report())
    send_report(token, {"status": "error", "message": "Codex 暫時限流（HTTP 429）"})
    stale_for(admin_db, account_id, 26)
    assert maintenance.alert_stuck_accounts() == 1 and "HTTP 429" in fake_iam.accepted[0]["message"]


def test_an_account_that_never_succeeded_is_counted_from_when_it_was_created(alice, fake_iam, admin_db):
    account_id, token = link(alice)
    send_report(token, {"status": "error", "message": "讀不到登入"})
    assert maintenance.alert_stuck_accounts() == 0
    db_exec(admin_db, "UPDATE accounts SET created_at = now() - interval '30 hours' WHERE id = %s", (account_id,))
    assert maintenance.alert_stuck_accounts() == 1


def test_a_healthy_or_never_reported_account_is_not_stuck(alice, fake_iam, admin_db):
    healthy, token = link(alice, "codex", "正常")
    send_report(token, ok_report())
    stale_for(admin_db, healthy, 48)  # 很久以前成功過，但目前狀態是 ok（久未回報由另一條規則處理）
    link(alice, "claude", "還沒回報")
    assert maintenance.alert_stuck_accounts() == 0


def test_alerts_off_means_no_stuck_alert_and_nothing_is_backfilled(alice, fake_iam, admin_db):
    account_id, token = link(alice)
    send_report(token, ok_report())
    send_report(token, IDLE)
    stale_for(admin_db, account_id, 30)
    alice.put("/api/preferences", json={"alerts_enabled": False})
    maintenance.alert_stuck_accounts()
    alice.put("/api/preferences", json={"alerts_enabled": True})
    maintenance.alert_stuck_accounts()
    assert fake_iam.notifications == []


def test_renewable_must_be_a_boolean(alice):
    _, token = link(alice)
    assert send_report(token, {"status": "auth_failed", "renewable": "maybe"}).status_code == 422


def test_run_once_includes_the_stuck_check(alice, fake_iam, admin_db):
    account_id, token = link(alice)
    send_report(token, ok_report())
    send_report(token, IDLE)
    stale_for(admin_db, account_id, 25)
    maintenance.run_once()
    assert len(fake_iam.accepted) == 1
