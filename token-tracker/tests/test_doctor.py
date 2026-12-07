"""上線前自我檢查（V1-S5-04）：設定齊全、資料庫結構到位、沒有把測試資料與示範帳號帶進正式環境。"""

import json

import pytest

from backend import doctor
from backend.config import config

from .conftest import ADMIN, USER, link, ok_report, send_report


def holders(*pairs):
    return [{"preferred_username": name, "name": name.title(), "active": True, "roles": roles} for name, roles in pairs]


@pytest.fixture
def production_like(fake_iam, monkeypatch):
    """設定齊全的環境（fake_iam 已經給了 IAM 憑證）。"""
    monkeypatch.setattr(config, "gateway_secret_configured", True)
    monkeypatch.setattr(config, "link_key", "k" * 40)
    monkeypatch.setattr(config, "maintenance_enabled", True)
    fake_iam.client_users = holders(("alice", [USER]), ("boss", [ADMIN]))
    return fake_iam


def levels(checks):
    return {check.name: check.level for check in checks}


def test_a_healthy_environment_has_no_fail_and_no_warn(alice, production_like):
    _, token = link(alice)
    send_report(token, ok_report())
    checks = doctor.run_checks()
    assert [c for c in checks if c.level != doctor.OK] == [], [(c.name, c.detail) for c in checks if c.level != doctor.OK]
    assert doctor.main([]) == 0


def test_missing_secrets_are_failures(fake_iam, monkeypatch):
    monkeypatch.setattr(config, "gateway_secret_configured", False)
    monkeypatch.setattr(config, "oauth_client_secret", "")
    monkeypatch.setattr(config, "db_password", "")
    result = levels(doctor.check_settings())
    assert result["session 簽章金鑰"] == doctor.FAIL and result["中央 IAM 憑證"] == doctor.FAIL and result["資料庫密碼"] == doctor.FAIL


def test_no_link_key_is_only_a_warning(monkeypatch):
    monkeypatch.setattr(config, "link_key", "")
    result = {c.name: c for c in doctor.check_settings()}
    assert result["連結碼金鑰"].level == doctor.WARN and "還原到測試環境" in result["連結碼金鑰"].detail


def test_demo_and_test_members_in_production_are_failures(alice, production_like):
    demo = __import__("tests.conftest", fromlist=["make_client"]).make_client("demo.user", [USER], "示範")
    link(demo, "codex", "Codex 示範")
    production_like.client_users = holders(("alice", [USER]), ("boss", [ADMIN]), ("demo.user", [USER]), ("meeting_admin", [USER]))
    result = {c.name: c for c in doctor.run_checks()}
    assert result["沒有示範／測試成員的連結"].level == doctor.FAIL and "demo.user" in result["沒有示範／測試成員的連結"].detail
    assert result["沒有示範帳號持有角色"].level == doctor.FAIL and "meeting_admin" in result["沒有示範帳號持有角色"].detail
    assert doctor.main([]) == 1


def test_members_who_lost_their_role_are_flagged_as_a_warning(alice, production_like):
    link(alice)
    production_like.client_users = holders(("boss", [ADMIN]))
    result = {c.name: c for c in doctor.run_checks()}
    assert result["成員都還有角色"].level == doctor.WARN and "alice" in result["成員都還有角色"].detail


def test_demo_looking_account_names_are_a_warning(alice, production_like):
    link(alice, "codex", "模擬：快用完")
    assert levels(doctor.run_checks())["沒有示範名稱的帳號"] == doctor.WARN


def test_nobody_holding_the_admin_role_is_a_warning(alice, production_like):
    production_like.client_users = holders(("alice", [USER]))
    assert levels(doctor.run_checks())["有管理者"] == doctor.WARN


@pytest.mark.parametrize("status", [401, 500])
def test_iam_problems_are_failures_with_a_reason(alice, production_like, status):
    production_like.directory_status = status
    result = {c.name: c for c in doctor.run_checks()}
    assert result["中央 IAM"].level == doctor.FAIL and str(status) in result["中央 IAM"].detail


def test_legacy_link_codes_are_counted_once_the_key_is_set(alice, production_like, monkeypatch):
    monkeypatch.setattr(config, "link_key", "")
    link(alice, "codex", "舊格式")
    monkeypatch.setattr(config, "link_key", "k" * 40)
    result = {c.name: c for c in doctor.run_checks()}
    assert result["連結碼保管格式"].level == doctor.WARN and "1 個舊格式" in result["連結碼保管格式"].detail


def test_missing_tables_are_reported_as_a_failed_migration(production_like, monkeypatch):
    monkeypatch.setattr(doctor, "REQUIRED_TABLES", doctor.REQUIRED_TABLES + ("table_that_does_not_exist",))
    result = {c.name: c for c in doctor.run_checks()}
    assert result["資料表與 migration"].level == doctor.FAIL and "table_that_does_not_exist" in result["資料表與 migration"].detail


def test_json_output_and_exit_code(production_like, capsys):
    assert doctor.main(["--json"]) in (0, 1)
    parsed = json.loads(capsys.readouterr().out)
    assert {"level", "name", "detail"} <= set(parsed[0])


def test_the_report_never_prints_secrets(alice, production_like, capsys):
    production_like.client_users = holders(("alice", [USER]), ("boss", [ADMIN]))
    link(alice)
    doctor.main([])
    out = capsys.readouterr().out
    for secret in (config.oauth_client_secret, config.link_key, config.db_password, config.gateway_secret):
        assert secret and secret not in out
