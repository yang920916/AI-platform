"""部署後自我檢查（python -m backend.doctor）。"""

from backend import doctor
from backend.config import config
from backend.doctor import FAIL, OK, WARN


def statuses(results):
    return [(s, m) for s, m in results if s != "="]


def find(results, text):
    return next((s for s, m in results if text in m), None)


def test_a_healthy_deployment_has_no_problems(boss, fake_iam, monkeypatch):
    monkeypatch.setattr(config, "gateway_secret_configured", True)
    fake_iam.client_users = [{"preferred_username": "boss", "name": "主管", "active": True, "roles": ["MK_Dashboard:admin"]}]
    results = doctor.run()
    assert all(status != FAIL for status, _ in results), [m for s, m in results if s == FAIL]
    assert find(results, "資料庫連得上") == OK and find(results, "最小權限") == OK and find(results, "不能修改資料庫結構") == OK
    assert find(results, "操作紀錄在資料庫層不能被修改或刪除") == OK and find(results, "資料庫結構是最新的") == OK
    assert find(results, "中央 IAM 連得上，憑證正確（1 位帳號有 MK_Dashboard 角色，其中 1 位主管）") == OK
    assert find(results, "每日提醒開啟") == OK and find(results, "前端檔案齊全") == OK


def test_it_never_prints_secrets(boss, fake_iam, capsys, monkeypatch):
    monkeypatch.setattr(config, "oauth_client_secret", "SUPER-SECRET-VALUE")
    monkeypatch.setattr(config, "db_password", config.db_password)
    doctor.main()
    output = capsys.readouterr().out
    for secret in ("SUPER-SECRET-VALUE", config.db_password, config.gateway_secret):
        assert secret not in output


def test_missing_secrets_are_called_out(boss, fake_iam, monkeypatch):
    monkeypatch.setattr(config, "gateway_secret_configured", False)
    monkeypatch.setattr(config, "oauth_client_secret", "")
    results = doctor.run()
    assert find(results, "沒有設定 MK_DASHBOARD_GATEWAY_SECRET") == WARN  # 不影響使用，但重啟會登出所有人
    assert find(results, "沒有設定 MK_DASHBOARD_IAM_CLIENT_SECRET") == FAIL  # 無法登入
    assert find(results, "略過中央 IAM 檢查") == WARN


def test_a_wrong_iam_credential_is_a_failure_with_a_hint(boss, fake_iam):
    fake_iam.directory_status = 401
    results = doctor.run()
    message = next(m for s, m in results if s == FAIL)
    assert "中央 IAM" in message and "register-mk-dashboard" in message and "MK_DASHBOARD_IAM_CLIENT_SECRET" in message


def test_an_unreachable_iam_is_a_failure(boss, monkeypatch):
    monkeypatch.setattr(config, "iam_internal_url", "http://127.0.0.1:9")
    assert any(s == FAIL and "中央 IAM" in m for s, m in doctor.run())


def test_no_admin_yet_is_a_warning(boss, fake_iam):
    fake_iam.client_users = [{"preferred_username": "e0002", "name": "阿花", "active": True, "roles": ["MK_Dashboard:user"]}]
    assert find(doctor.run(), "還沒有任何帳號被授予 MK_Dashboard:admin") == WARN


def test_empty_data_and_disabled_reminders_are_warnings(boss, fake_iam, monkeypatch):
    monkeypatch.setattr(config, "reminders_enabled", False)
    results = doctor.run()
    assert find(results, "目前沒有任何專案與任務") == WARN and find(results, "每日提醒目前是關閉的") == WARN


def test_a_failed_reminder_run_is_surfaced(boss, fake_iam, admin_db):
    cur = admin_db.cursor()
    cur.execute("INSERT INTO mk_dashboard_test.reminder_runs(run_date, status, recipients, sent, failed) VALUES (current_date, 'failed', 2, 0, 2)")
    cur.execute("INSERT INTO mk_dashboard_test.reminder_deliveries(run_date, username, task_count, title, message, target_path, status, last_error) VALUES (current_date, 'e0004', 1, 't', 'm', '/', 'failed', '中央 IAM 找不到這位收件人')")
    assert find(doctor.run(), "全部失敗") == WARN


def test_a_missing_table_is_reported_with_the_fix(boss, fake_iam, admin_db):
    cur = admin_db.cursor()
    cur.execute("ALTER TABLE mk_dashboard_test.reminder_deliveries RENAME TO reminder_deliveries_gone")
    try:
        message = next(m for s, m in doctor.run() if s == FAIL and "資料庫結構不是最新" in m)
        assert "reminder_deliveries" in message and "docker compose up -d --build" in message
    finally:
        cur.execute("ALTER TABLE mk_dashboard_test.reminder_deliveries_gone RENAME TO reminder_deliveries")


def test_a_database_outage_gives_a_plain_reason(boss, monkeypatch):
    from backend import database

    def broken(*args, **kwargs):
        raise RuntimeError("無法連線到資料庫")

    monkeypatch.setattr(database, "get_pool", broken)
    results = doctor.run()
    assert any(s == FAIL and "資料庫連不上" in m and "MK_DASHBOARD_DB_PASSWORD" in m for s, m in results)


def test_exit_code_reflects_failures(boss, fake_iam, monkeypatch):
    monkeypatch.setattr(config, "gateway_secret_configured", True)
    fake_iam.client_users = [{"preferred_username": "boss", "name": "主管", "active": True, "roles": ["MK_Dashboard:admin"]}]
    assert doctor.main() == 0
    fake_iam.directory_status = 401
    assert doctor.main() == 1
