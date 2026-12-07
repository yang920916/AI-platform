"""回報程式送來的額度數字：驗證、狀態（即時／參考值／無法取得）、重複帳號偵測。"""

import time

from fastapi.testclient import TestClient

from backend.main import app

from .conftest import IDENTITY_A, IDENTITY_B, account_card, db_exec, link, ok_report, send_report


def test_ok_report_shows_live_numbers(alice):
    account_id, token = link(alice)
    response = send_report(token, ok_report(five=63, weekly=11))
    assert response.status_code == 200 and response.json()["ok"] is True and response.json()["interval"] >= 60
    card = account_card(alice, account_id)
    assert card["status"] == "live" and card["message"] == ""
    assert card["plan"] == "Pro" and card["account_hint"] == "al***@example.com"
    five, weekly = card["windows"]["five_hour"], card["windows"]["weekly"]
    assert (five["used_percent"], five["remaining_percent"]) == (63.0, 37.0)
    assert (weekly["used_percent"], weekly["remaining_percent"]) == (11.0, 89.0)
    assert five["resets_at"] > time.time() and not five["rolled_over"]


def test_second_report_replaces_the_first_and_keeps_only_the_latest(alice, admin_db):
    from .conftest import db_one

    account_id, token = link(alice)
    send_report(token, ok_report(five=10))
    send_report(token, ok_report(five=20))
    assert account_card(alice, account_id)["windows"]["five_hour"]["used_percent"] == 20.0
    assert db_one(admin_db, "SELECT count(*) FROM snapshots WHERE account_id = %s", (account_id,))[0] == 1


def test_window_past_its_reset_time_is_shown_as_reset_not_as_a_stale_percentage(alice):
    account_id, token = link(alice)
    send_report(token, ok_report(five=90, five_reset=int(time.time()) - 60))
    five = account_card(alice, account_id)["windows"]["five_hour"]
    assert five["rolled_over"] is True and five["used_percent"] is None and five["remaining_percent"] is None
    assert five["last_used_percent"] == 90.0


def test_only_one_window_reported(alice):
    account_id, token = link(alice, "claude", "Claude")
    assert send_report(token, ok_report(five=40, weekly=None)).status_code == 200
    card = account_card(alice, account_id)
    assert card["windows"]["weekly"] is None and card["windows"]["five_hour"]["used_percent"] == 40.0


def test_window_without_reset_time_is_accepted(alice):
    account_id, token = link(alice, "claude", "Claude")
    body = ok_report(five=0)
    body["five_hour"]["resets_at"] = None
    assert send_report(token, body).status_code == 200
    five = account_card(alice, account_id)["windows"]["five_hour"]
    assert five["used_percent"] == 0.0 and five["resets_at"] is None and five["rolled_over"] is False


def test_failed_report_keeps_last_good_numbers_as_reference(alice):
    account_id, token = link(alice)
    send_report(token, ok_report(five=55))
    failed = {"status": "auth_failed", "message": "授權已過期，請在這台電腦用該帳號開一次 Codex"}
    assert send_report(token, failed).status_code == 200
    card = account_card(alice, account_id)
    assert card["status"] == "stale" and "授權已過期" in card["message"]
    assert card["windows"]["five_hour"]["used_percent"] == 55.0  # 參考值
    assert card["last_ok_at"] is not None


def test_never_succeeded_is_unavailable_with_reason(alice):
    account_id, token = link(alice)
    send_report(token, {"status": "error", "message": "連不上供應商"})
    card = account_card(alice, account_id)
    assert card["status"] == "unavailable" and card["message"] == "連不上供應商"
    assert card["windows"] == {"five_hour": None, "weekly": None}


def test_quiet_agent_turns_live_into_reference(alice, admin_db):
    account_id, token = link(alice)
    send_report(token, ok_report())
    assert account_card(alice, account_id)["status"] == "live"
    db_exec(admin_db, "UPDATE snapshots SET reported_at = now() - interval '2 hours' WHERE account_id = %s", (account_id,))
    card = account_card(alice, account_id)
    assert card["status"] == "stale" and "沒有收到回報" in card["message"] and "2 小時" in card["message"]


def test_recovery_goes_back_to_live(alice):
    account_id, token = link(alice)
    send_report(token, ok_report())
    send_report(token, {"status": "error", "message": "暫時失敗"})
    assert account_card(alice, account_id)["status"] == "stale"
    send_report(token, ok_report(five=5))
    card = account_card(alice, account_id)
    assert card["status"] == "live" and card["message"] == ""


def test_report_validation(alice):
    _, token = link(alice)
    bad = [
        ok_report(five=101),
        ok_report(five=-1),
        ok_report(five_reset=5),  # 不是合理的時間
        ok_report(identity="not hex!"),
        {"status": "weird"},
        {"status": "ok"},  # ok 卻沒有任何額度
        ok_report(five=None, weekly=None),
        ok_report(account_hint="x" * 200),
    ]
    for body in bad:
        assert send_report(token, body).status_code == 422, body


def test_control_characters_in_text_fields_are_stripped(alice):
    account_id, token = link(alice)
    send_report(token, ok_report(plan="Pro\x00\x1b[31m", account_hint="a\nb"))
    card = account_card(alice, account_id)
    assert "\x00" not in card["plan"] and "\x1b" not in card["plan"] and "\n" not in card["account_hint"]


def test_provider_mismatch_is_rejected_clearly(alice):
    _, token = link(alice, "claude", "Claude")
    response = send_report(token, ok_report(provider="codex"))
    assert response.status_code == 422 and "Claude" in response.json()["detail"]


def test_missing_wrong_or_malformed_link_token_is_401(alice):
    link(alice)
    agent = TestClient(app)
    assert agent.post("/api/agent/report", json=ok_report()).status_code == 401
    for header in ("Bearer tt_nope", "Bearer ", "Basic abc", "Bearer " + "x" * 300):
        assert agent.post("/api/agent/report", json=ok_report(), headers={"Authorization": header}).status_code == 401
    assert agent.get("/api/agent/poll").status_code == 401


def test_a_logged_in_cookie_is_not_a_link_token(alice):
    link(alice)
    assert alice.post("/api/agent/report", json=ok_report()).status_code == 401
    assert alice.get("/api/agent/poll").status_code == 401


def test_same_member_cannot_link_the_same_provider_account_twice(alice):
    first_id, first_token = link(alice, "codex", "Codex 一")
    second_id, second_token = link(alice, "codex", "Codex 二")
    assert send_report(first_token, ok_report(identity=IDENTITY_A)).status_code == 200

    response = send_report(second_token, ok_report(identity=IDENTITY_A))
    assert response.status_code == 409 and response.json()["code"] == "duplicate"
    assert "Codex 一" in response.json()["detail"]
    card = account_card(alice, second_id)
    assert card["status"] == "unavailable" and "Codex 一" in card["message"]  # 網頁上看得到原因
    assert card["windows"]["five_hour"] is None  # 重複帳號的數字不收


def test_a_different_account_under_the_same_member_is_fine(alice):
    _, first = link(alice, "codex", "Codex 一")
    _, second = link(alice, "codex", "Codex 二")
    assert send_report(first, ok_report(identity=IDENTITY_A)).status_code == 200
    assert send_report(second, ok_report(identity=IDENTITY_B)).status_code == 200


def test_different_members_may_track_the_same_provider_account(alice, bob):
    """共用的公司席位：兩個人各自連結，彼此不衝突（企劃書 3.1 只擋「同一位成員」重複）。"""
    _, a = link(alice)
    _, b = link(bob)
    assert send_report(a, ok_report(identity=IDENTITY_A)).status_code == 200
    assert send_report(b, ok_report(identity=IDENTITY_A)).status_code == 200


def test_same_identity_on_different_providers_is_not_a_duplicate(alice):
    _, codex = link(alice, "codex", "Codex")
    _, claude = link(alice, "claude", "Claude")
    assert send_report(codex, ok_report(identity=IDENTITY_A)).status_code == 200
    assert send_report(claude, ok_report(identity=IDENTITY_A)).status_code == 200


def test_link_is_bound_to_the_first_identity(alice):
    account_id, token = link(alice)
    assert send_report(token, ok_report(identity=IDENTITY_A, five=30)).status_code == 200
    response = send_report(token, ok_report(identity=IDENTITY_B, five=99))
    assert response.status_code == 409 and response.json()["code"] == "identity_changed"
    card = account_card(alice, account_id)
    assert card["windows"]["five_hour"]["used_percent"] == 30.0  # 另一個帳號的數字沒有蓋掉舊的
    assert "另一個供應商帳號" in card["message"]


def test_report_without_identity_still_works(alice):
    account_id, token = link(alice)
    assert send_report(token, ok_report(identity=None)).status_code == 200
    assert account_card(alice, account_id)["status"] == "live"


def test_report_after_account_is_disabled_is_401(alice, boss):
    account_id, token = link(alice)
    assert boss.delete(f"/api/admin/accounts/{account_id}").status_code == 200
    assert send_report(token, ok_report()).status_code == 401
