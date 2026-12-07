"""管理者總覽、停用、稽核紀錄、失去角色後自動清除。"""

import time

import psycopg2
import pytest

from backend import database, maintenance
from backend.config import config

from .conftest import USER, ADMIN, admin_connect_kwargs, TEST_SCHEMA, db_exec, db_one, link, make_client, ok_report, send_report


def seed_overview(alice, bob):
    """alice：Codex 剩 10%、Claude 剩 80%；bob：Codex 剩 40%、一個還沒回報的帳號。"""
    a_codex, t1 = link(alice, "codex", "Codex 個人")
    a_claude, t2 = link(alice, "claude", "Claude 個人")
    b_codex, t3 = link(bob, "codex", "Bob Codex")
    b_new, _ = link(bob, "claude", "Bob 新帳號")
    send_report(t1, ok_report(five=90, weekly=20, identity="1" * 16))
    send_report(t2, ok_report(five=20, weekly=5, identity="2" * 16))
    send_report(t3, ok_report(five=60, weekly=30, identity="3" * 16))
    return {"a_codex": a_codex, "a_claude": a_claude, "b_codex": b_codex, "b_new": b_new}


def test_overview_is_sorted_by_least_remaining_with_unknown_last(alice, bob, boss):
    ids = seed_overview(alice, bob)
    body = boss.get("/api/admin/accounts").json()
    order = [a["id"] for a in body["accounts"]]
    assert order == [ids["a_codex"], ids["b_codex"], ids["a_claude"], ids["b_new"]]
    first = body["accounts"][0]
    assert first["owner_username"] == "alice" and first["owner_name"] == "愛麗絲" and first["min_remaining_percent"] == 10.0
    assert body["accounts"][-1]["status"] == "pending"
    assert body["summary"] == {"total": 4, "live": 3, "stale": 0, "unavailable": 0, "pending": 1}


def test_every_admin_sees_the_accounts_that_another_admin_linked():
    """管理者自己連結的帳號（例如公司席位），其他每一位管理者都要在「全公司總覽」看得到；
    「我的帳號」才是只有自己的（成員之間互相看不到）。"""
    first_admin = make_client("platform", [ADMIN], "第一位管理者")
    link(first_admin, "codex", "公司席位 Codex")
    link(first_admin, "claude", "公司席位 Claude")
    second_admin = make_client("other", [ADMIN], "另一位管理者")

    shown = second_admin.get("/api/admin/accounts").json()["accounts"]
    assert sorted(a["display_name"] for a in shown) == ["公司席位 Claude", "公司席位 Codex"]
    assert {a["owner_username"] for a in shown} == {"platform"} and {a["owner_name"] for a in shown} == {"第一位管理者"}
    # 「我的帳號」只列自己連結的：另一位管理者那一頁本來就是空的，要到「全公司總覽」才看得到全公司
    assert second_admin.get("/api/accounts").json()["accounts"] == []


def test_a_plain_member_sees_only_their_own_accounts_and_nothing_of_the_overview(alice, bob):
    link(alice, "codex", "Alice Codex")
    link(bob, "claude", "Bob Claude")
    assert [a["display_name"] for a in alice.get("/api/accounts").json()["accounts"]] == ["Alice Codex"]
    assert alice.get("/api/admin/accounts").status_code == 403


def test_overview_filters(alice, bob, boss):
    ids = seed_overview(alice, bob)
    by_provider = boss.get("/api/admin/accounts?provider=claude").json()["accounts"]
    assert {a["id"] for a in by_provider} == {ids["a_claude"], ids["b_new"]}
    by_status = boss.get("/api/admin/accounts?status=pending").json()["accounts"]
    assert [a["id"] for a in by_status] == [ids["b_new"]]
    by_text = boss.get("/api/admin/accounts?q=鮑伯").json()["accounts"]
    assert {a["owner_username"] for a in by_text} == {"bob"}
    assert boss.get("/api/admin/accounts?q=zzz").json()["accounts"] == []


def test_overview_never_contains_credentials_or_link_tokens(alice, bob, boss):
    seed_overview(alice, bob)
    text = boss.get("/api/admin/accounts").text
    for forbidden in ("link_token", "token_hash", "identity", "tt_"):
        assert forbidden not in text


def test_admin_disables_a_link_and_it_is_audited(alice, boss):
    account_id, token = link(alice, "codex", "離職同事的帳號")
    send_report(token, ok_report(five=85))
    response = boss.delete(f"/api/admin/accounts/{account_id}?reason=人員離職")
    assert response.status_code == 200
    assert alice.get("/api/accounts").json()["accounts"] == []
    assert boss.get("/api/admin/accounts").json()["accounts"] == []
    assert send_report(token, ok_report()).status_code == 401
    entry = next(e for e in boss.get("/api/admin/audit").json()["entries"] if e["action"] == "admin_disabled")
    assert entry["actor"] == "boss" and entry["owner_username"] == "alice" and entry["account_label"] == "離職同事的帳號"
    assert "人員離職" in entry["detail"]


def test_admin_disable_unknown_account_is_404(boss):
    assert boss.delete("/api/admin/accounts/00000000-0000-0000-0000-000000000000").status_code == 404


def test_member_cannot_disable_others_through_the_admin_api(alice, bob):
    account_id, _ = link(bob)
    assert alice.delete(f"/api/admin/accounts/{account_id}").status_code == 403


def test_audit_records_link_rotate_unlink_with_who_when_which(alice, boss):
    account_id, _ = link(alice, "claude", "Claude 個人")
    alice.post(f"/api/accounts/{account_id}/rotate")
    alice.delete(f"/api/accounts/{account_id}")
    body = boss.get("/api/admin/audit").json()
    assert [e["action"] for e in body["entries"]] == ["unlinked", "rotated", "linked"]  # 新的在前
    for entry in body["entries"]:
        assert entry["actor"] == "alice" and entry["owner_username"] == "alice" and entry["account_label"] == "Claude 個人"
        assert entry["at"] <= time.time() + 1 and entry["account_id"] == account_id
    assert body["total"] == 3


def test_audit_pagination(alice, boss):
    for i in range(5):
        link(alice, "codex", f"帳號 {i}")
    page = boss.get("/api/admin/audit?limit=2&offset=2").json()
    assert page["total"] == 5 and len(page["entries"]) == 2
    assert boss.get("/api/admin/audit?limit=0").status_code == 422


def test_audit_log_cannot_be_modified_or_deleted_by_the_application_account(alice):
    account_id, _ = link(alice)
    conn = psycopg2.connect(host=admin_connect_kwargs()["host"], port=admin_connect_kwargs()["port"], dbname=admin_connect_kwargs()["dbname"],
                            user=config.db_user, password=config.db_password)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"SET search_path = {TEST_SCHEMA}")
    for statement in ("UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            cur.execute(statement)
    cur.execute("SELECT count(*) FROM audit_log")
    assert cur.fetchone()[0] == 1
    conn.close()


def test_audit_retention_removes_only_entries_older_than_a_year(alice, admin_db):
    link(alice)
    db_exec(admin_db, "INSERT INTO audit_log (at, actor, action, owner_username) VALUES (now() - interval '13 months', 'old', 'linked', 'x')")
    db_exec(admin_db, "INSERT INTO audit_log (at, actor, action, owner_username) VALUES (now() - interval '11 months', 'recent', 'linked', 'x')")
    assert maintenance.purge_audit() == 1
    remaining = db_one(admin_db, "SELECT array_agg(actor ORDER BY id) FROM audit_log")[0]
    assert "old" not in remaining and "recent" in remaining and "alice" in remaining


def test_purge_function_takes_no_arguments_so_it_cannot_be_told_to_delete_everything(alice):
    link(alice)
    with pytest.raises(Exception):
        database.fetch_all("SELECT purge_old_audit('0 seconds'::interval)")
    assert database.fetch_one("SELECT count(*) AS n FROM audit_log")["n"] == 1


# --- 失去角色後自動清除（企劃書 3.7 / V1-S4-07）---

def holders(*pairs):
    return [{"preferred_username": name, "name": display, "active": True, "roles": roles} for name, display, roles in pairs]


def test_member_who_lost_the_role_is_cleared_and_audited(alice, bob, boss, fake_iam):
    a_id, a_token = link(alice)
    b_id, _ = link(bob)
    send_report(a_token, ok_report(five=85))
    fake_iam.client_users = holders(("bob", "鮑伯", [USER]), ("boss", "主管", [ADMIN]))  # alice 不在名單裡了
    result = maintenance.sync_access()
    assert result["revoked"] == 1
    assert {a["owner_username"] for a in boss.get("/api/admin/accounts").json()["accounts"]} == {"bob"}
    assert send_report(a_token, ok_report()).status_code == 401
    entry = next(e for e in boss.get("/api/admin/audit").json()["entries"] if e["action"] == "access_revoked")
    assert entry["actor"] == "system" and entry["owner_username"] == "alice" and entry["account_id"] == a_id


def test_inactive_or_other_system_roles_count_as_lost(alice, bob, fake_iam):
    link(alice)
    link(bob)
    fake_iam.client_users = [
        {"preferred_username": "alice", "name": "愛麗絲", "active": False, "roles": [USER]},  # 已停用
        {"preferred_username": "bob", "name": "鮑伯", "active": True, "roles": ["MK_Dashboard:user"]},  # 只有別的系統的角色
        {"preferred_username": "boss", "name": "主管", "active": True, "roles": [ADMIN]},
    ]
    assert maintenance.sync_access()["revoked"] == 2


def test_sync_updates_display_names_for_members_who_keep_the_role(alice, fake_iam, admin_db):
    account_id, _ = link(alice)
    fake_iam.client_users = holders(("alice", "愛麗絲（改名）", [USER]))
    assert maintenance.sync_access()["revoked"] == 0
    assert db_one(admin_db, "SELECT owner_name FROM accounts WHERE id = %s", (account_id,))[0] == "愛麗絲（改名）"


@pytest.mark.parametrize("status", [401, 500])
def test_iam_unavailable_clears_nothing(alice, fake_iam, status):
    link(alice)
    fake_iam.directory_status = status
    result = maintenance.sync_access()
    assert result["revoked"] == 0 and result["skipped"]
    assert len(alice.get("/api/accounts").json()["accounts"]) == 1


def test_empty_directory_is_treated_as_unreliable_and_clears_nothing(alice, fake_iam):
    link(alice)
    fake_iam.client_users = []
    result = maintenance.sync_access()
    assert result["revoked"] == 0
    assert len(alice.get("/api/accounts").json()["accounts"]) == 1


def test_sync_without_iam_credentials_is_skipped(alice, monkeypatch):
    monkeypatch.setattr(config, "oauth_client_secret", "")
    link(alice)
    assert maintenance.sync_access()["skipped"]
    assert len(alice.get("/api/accounts").json()["accounts"]) == 1


def test_run_once_survives_everything_being_down(alice, monkeypatch):
    link(alice)
    monkeypatch.setattr(config, "iam_internal_url", "http://127.0.0.1:9")
    monkeypatch.setattr(config, "oauth_client_secret", "x")
    maintenance._last_sync = 0.0
    maintenance.run_once(now=time.time())  # 不能丟例外
    assert len(alice.get("/api/accounts").json()["accounts"]) == 1
