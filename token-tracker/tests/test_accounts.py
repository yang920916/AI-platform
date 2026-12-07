"""連結帳號、改名、換連結碼、斷開、立即更新、提醒設定。"""

import time

from fastapi.testclient import TestClient

from backend.config import config
from backend.main import app

from .conftest import account_card, db_one, link, ok_report, send_report


def test_link_shows_token_once_and_stores_only_a_hash(alice, admin_db):
    account_id, token = link(alice, "claude", "Claude 個人")
    assert token.startswith("tt_") and len(token) > 30

    # 之後的任何查詢都拿不到連結碼
    assert token not in alice.get("/api/accounts").text
    assert "link_token" not in alice.get("/api/accounts").text

    # 資料庫裡任何欄位都不含明文
    row = db_one(admin_db, "SELECT row_to_json(a)::text FROM accounts a WHERE id = %s", (account_id,))[0]
    assert token not in row
    assert db_one(admin_db, "SELECT link_token_hash FROM accounts WHERE id = %s", (account_id,))[0] != token


def test_new_account_is_pending_until_first_report(alice):
    account_id, _ = link(alice)
    card = account_card(alice, account_id)
    assert card["status"] == "pending" and card["windows"]["five_hour"] is None
    assert "還沒有收到第一次回報" in card["message"]


def test_member_can_link_several_accounts_with_custom_names(alice):
    link(alice, "codex", "Codex 個人")
    link(alice, "codex", "Codex 公司")
    link(alice, "claude", "Claude 個人")
    names = [card["display_name"] for card in alice.get("/api/accounts").json()["accounts"]]
    assert sorted(names) == ["Claude 個人", "Codex 個人", "Codex 公司"]


def test_names_must_be_unique_per_member_but_not_across_members(alice, bob):
    link(alice, "codex", "主帳號")
    response = alice.post("/api/accounts", json={"provider": "claude", "display_name": " 主帳號 "})
    assert response.status_code == 409 and "主帳號" in response.json()["detail"]
    assert bob.post("/api/accounts", json={"provider": "codex", "display_name": "主帳號"}).status_code == 201


def test_name_and_provider_validation(alice):
    assert alice.post("/api/accounts", json={"provider": "codex", "display_name": "   "}).status_code == 422
    assert alice.post("/api/accounts", json={"provider": "codex", "display_name": "x" * 41}).status_code == 422
    assert alice.post("/api/accounts", json={"provider": "gemini", "display_name": "x"}).status_code == 422
    assert alice.post("/api/accounts", json={"display_name": "x"}).status_code == 422


def test_account_limit_per_member(alice, monkeypatch):
    monkeypatch.setattr(config, "max_accounts_per_user", 2)
    link(alice, "codex", "一")
    link(alice, "codex", "二")
    response = alice.post("/api/accounts", json={"provider": "codex", "display_name": "三"})
    assert response.status_code == 409 and "最多" in response.json()["detail"]


def test_rename(alice):
    account_id, _ = link(alice, "codex", "舊名")
    link(alice, "codex", "別的")
    assert alice.patch(f"/api/accounts/{account_id}", json={"display_name": "新名"}).json()["account"]["display_name"] == "新名"
    assert alice.patch(f"/api/accounts/{account_id}", json={"display_name": "別的"}).status_code == 409
    assert alice.patch(f"/api/accounts/{account_id}", json={"display_name": ""}).status_code == 422


def test_members_cannot_see_or_touch_each_others_accounts(alice, bob):
    account_id, _ = link(alice)
    assert bob.get("/api/accounts").json()["accounts"] == []
    for call in (
        lambda: bob.patch(f"/api/accounts/{account_id}", json={"display_name": "偷改"}),
        lambda: bob.delete(f"/api/accounts/{account_id}"),
        lambda: bob.post(f"/api/accounts/{account_id}/rotate"),
        lambda: bob.post(f"/api/accounts/{account_id}/refresh"),
    ):
        assert call().status_code == 404  # 不透露別人有沒有這個帳號
    assert account_card(alice, account_id)["display_name"] != "偷改"


def test_invalid_account_id_is_rejected(alice):
    assert alice.delete("/api/accounts/not-a-uuid").status_code == 422


def test_unlink_deletes_account_snapshot_and_state(alice, admin_db):
    account_id, token = link(alice)
    assert send_report(token, ok_report(five=85)).status_code == 200
    assert alice.delete(f"/api/accounts/{account_id}").json() == {"ok": True}
    assert alice.get("/api/accounts").json()["accounts"] == []
    for table in ("accounts", "snapshots", "alert_state"):
        column = "id" if table == "accounts" else "account_id"
        assert db_one(admin_db, f"SELECT count(*) FROM {table} WHERE {column} = %s", (account_id,))[0] == 0
    # 回報程式再送，得到 401
    assert send_report(token, ok_report()).status_code == 401


def test_rotating_link_token_revokes_the_old_one(alice):
    account_id, old_token = link(alice)
    assert send_report(old_token, ok_report()).status_code == 200
    response = alice.post(f"/api/accounts/{account_id}/rotate")
    new_token = response.json()["link_token"]
    assert new_token != old_token
    assert send_report(old_token, ok_report()).status_code == 401
    assert send_report(new_token, ok_report()).status_code == 200


def test_refresh_request_has_a_minimum_interval_and_agent_sees_it(alice):
    account_id, token = link(alice)
    agent = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    # 還沒回報過：程式要馬上回報第一次
    assert agent.get("/api/agent/poll", headers=headers).json()["refresh"] is False
    assert alice.post(f"/api/accounts/{account_id}/refresh").status_code == 200
    assert agent.get("/api/agent/poll", headers=headers).json()["refresh"] is True

    too_soon = alice.post(f"/api/accounts/{account_id}/refresh")
    assert too_soon.status_code == 429 and "秒後再試" in too_soon.json()["detail"]

    # 回報之後，「要求更新」就完成了
    assert send_report(token, ok_report()).status_code == 200
    assert agent.get("/api/agent/poll", headers=headers).json()["refresh"] is False


def test_refresh_allowed_again_after_the_minimum_interval(alice, admin_db):
    from .conftest import db_exec

    account_id, _ = link(alice)
    assert alice.post(f"/api/accounts/{account_id}/refresh").status_code == 200
    db_exec(admin_db, "UPDATE accounts SET refresh_requested_at = now() - interval '2 minutes' WHERE id = %s", (account_id,))
    assert alice.post(f"/api/accounts/{account_id}/refresh").status_code == 200


def test_preferences_default_on_and_can_be_turned_off(alice, bob):
    assert alice.get("/api/preferences").json() == {"alerts_enabled": True}
    assert alice.put("/api/preferences", json={"alerts_enabled": False}).json() == {"alerts_enabled": False}
    assert alice.get("/api/preferences").json() == {"alerts_enabled": False}
    assert bob.get("/api/preferences").json() == {"alerts_enabled": True}  # 只影響自己


def test_owner_display_name_is_kept_in_sync(alice, admin_db):
    account_id, _ = link(alice)
    assert db_one(admin_db, "SELECT owner_name FROM accounts WHERE id = %s", (account_id,))[0] == "愛麗絲"


def test_the_contact_for_questions_is_exposed_only_when_configured(alice, monkeypatch):
    from backend.config import config

    monkeypatch.setattr(config, "contact", "")
    assert alice.get("/api/me").json()["contact"] == ""
    monkeypatch.setattr(config, "contact", "管理部 分機 1234")
    assert alice.get("/api/me").json()["contact"] == "管理部 分機 1234"
