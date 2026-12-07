"""第五期：個人偏好設定（存在帳號上、只能改自己的、只收白名單內的項目與值、不影響別人的畫面）。"""

from datetime import date

import pytest

from backend import preferences
from backend.database import cursor, transaction
from backend.reminders import digest

from .conftest import ADMIN, USER, make_client, member_data, op, project_data, task_data, uid


def put(client, data):
    return client.put("/api/preferences", json={"data": data})


def test_new_account_gets_the_defaults():
    body = make_client("e0002", [USER]).get("/api/preferences").json()
    assert body["preferences"] == preferences.DEFAULTS
    assert body["defaults"] == preferences.DEFAULTS


def test_every_setting_has_a_default_that_is_allowed():
    assert set(preferences.SETTINGS) == set(preferences.DEFAULTS)  # 新增項目時，允許的值與預設值要一起加
    for key, rule in preferences.SETTINGS.items():
        default = preferences.DEFAULTS[key]
        assert (isinstance(default, bool) if rule is bool else default in rule), key


def test_changes_are_merged_and_survive_a_new_session():
    client = make_client("e0002", [USER])
    assert put(client, {"theme": "aurora", "taskView": "board"}).status_code == 200
    second = put(client, {"density": "compact"}).json()["preferences"]
    assert second["theme"] == "aurora" and second["taskView"] == "board" and second["density"] == "compact"  # 第二次沒有蓋掉第一次
    assert second["homeView"] == "auto"  # 沒改過的仍是預設
    again = make_client("e0002", [USER]).get("/api/preferences").json()["preferences"]  # 換一個全新的連線（等於換電腦）
    assert again == second


def test_each_person_only_sees_their_own_settings():
    put(make_client("e0002", [USER]), {"theme": "aurora"})
    assert make_client("e0004", [USER]).get("/api/preferences").json()["preferences"]["theme"] == "tropical"
    assert make_client("boss", [ADMIN]).get("/api/preferences").json()["preferences"] == preferences.DEFAULTS


def test_the_account_comes_from_the_session_not_from_the_request():
    client = make_client("e0002", [USER])
    response = client.put("/api/preferences?username=e0004", json={"data": {"theme": "aurora"}, "username": "e0004"})
    assert response.status_code == 200
    assert make_client("e0004", [USER]).get("/api/preferences").json()["preferences"]["theme"] == "tropical"


@pytest.mark.parametrize(
    "bad",
    [
        {"nope": 1},                      # 不認得的項目
        {"theme": "neon"},                # 不允許的值
        {"theme": True},                  # 型別不對
        {"shortcuts": "yes"},             # 開關必須是真正的 true/false
        {"shortcuts": 1},
        {"homeView": ["tasks"]},
        {"hideDone": None},
    ],
)
def test_unknown_settings_and_values_are_refused_and_nothing_is_saved(bad):
    client = make_client("e0002", [USER])
    assert put(client, {"density": "compact", **bad}).status_code == 422
    assert client.get("/api/preferences").json()["preferences"]["density"] == "comfortable"  # 同一批裡的好項目也不會被存


def test_body_must_be_an_object():
    client = make_client("e0002", [USER])
    assert client.put("/api/preferences", json={"data": ["theme"]}).status_code == 422
    assert client.put("/api/preferences", json=["theme"]).status_code == 422


def test_login_and_role_are_required(anonymous):
    assert anonymous.get("/api/preferences").status_code == 401
    assert anonymous.put("/api/preferences", json={"data": {}}).status_code == 401
    assert make_client("nobody", ["x:y"]).get("/api/preferences").status_code == 403
    assert make_client("nobody", ["x:y"]).put("/api/preferences", json={"data": {}}).status_code == 403


def test_cross_site_write_is_blocked():
    client = make_client("e0002", [USER])
    assert client.put("/api/preferences", json={"data": {"theme": "aurora"}}, headers={"Origin": "http://evil.example"}).status_code == 403


def test_preferences_are_personal_so_no_audit_entry_and_no_sync_banner_for_others(boss, admin_db):
    before = boss.get("/api/revision").json()["revision"]
    assert put(make_client("e0002", [USER]), {"theme": "aurora"}).status_code == 200
    assert boss.get("/api/revision").json()["revision"] == before  # 別人的畫面不會跳出「有人更新了資料」
    cur = admin_db.cursor()
    cur.execute("SELECT count(*) FROM mk_dashboard_test.audit_log")
    assert cur.fetchone()[0] == 0


def test_unknown_keys_already_stored_are_ignored_when_reading(admin_db):
    """之後如果拿掉某個設定項目，舊資料裡的那一項不會讓畫面出錯。"""
    cur = admin_db.cursor()
    cur.execute("""INSERT INTO mk_dashboard_test.user_preferences (username, data) VALUES ('e0002', '{"retired":"x","theme":"aurora"}')""")
    prefs = make_client("e0002", [USER]).get("/api/preferences").json()["preferences"]
    assert "retired" not in prefs and prefs["theme"] == "aurora"


def test_the_database_only_accepts_a_json_object(admin_db):
    import psycopg2

    cur = admin_db.cursor()
    with pytest.raises(psycopg2.errors.CheckViolation):
        cur.execute("""INSERT INTO mk_dashboard_test.user_preferences (username, data) VALUES ('e0002', '[1,2]')""")


# ---------------------------------------------------------------- 每日提醒開關

def test_turning_off_the_daily_reminder_only_affects_that_person(boss):
    today = date(2026, 11, 4)
    ops = [
        op("role", "create", name="2D設計"),
        op("member", "upsert", id=uid(), data=member_data("阿花", "e0002", ["2D設計"])),
        op("member", "upsert", id=uid(), data=member_data("Maxine", "e0004", ["2D設計"])),
        op("project", "upsert", id=uid(), data=project_data("專案A")),
        op("task", "upsert", id=uid(), data=task_data(project="專案A", title="T1", owner="阿花", due="2026-11-03")),
        op("task", "upsert", id=uid(), data=task_data(project="專案A", title="T2", owner="Maxine", due="2026-11-03")),
    ]
    assert boss.post("/api/changes", json={"ops": ops}).status_code == 200

    def recipients():
        with transaction() as conn:
            return set(digest.collect(cursor(conn), today))

    assert recipients() == {"e0002", "e0004"}
    assert put(make_client("e0002", [USER]), {"dailyReminder": False}).status_code == 200
    assert recipients() == {"e0004"}  # 阿花關掉了；MAX 照常收到
    assert put(make_client("e0002", [USER]), {"dailyReminder": True}).status_code == 200
    assert recipients() == {"e0002", "e0004"}


def test_frontend_defaults_match_the_server_defaults():
    """prefs.js 的 PREF_DEFAULTS 要跟伺服器的 DEFAULTS 一致（伺服器讀不到時畫面用自己的預設值）。"""
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "backend" / "static" / "js" / "prefs.js").read_text(encoding="utf-8")
    block = re.search(r"const PREF_DEFAULTS = \{(.*?)\};", source, re.S).group(1)
    found = {k: (v == "true" if v in ("true", "false") else v.strip("'")) for k, v in re.findall(r"(\w+):\s*('[^']*'|true|false)", block)}
    assert found == preferences.DEFAULTS
