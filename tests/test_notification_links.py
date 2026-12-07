"""通知中心裡「行事曆到期／提醒」通知的連結：下游系統同步進來的項目，要連回來源系統那一筆。

測真正的函式與真正的 Postgres：項目走真正的 /api/client-calendar-sync，通知由真正的
ensure_calendar_notifications 建立，列表用真正登入後的 /api/notifications。

執行方式跟 tests/run_tests.py 相同（要連 Postgres；central-iam 的 .venv 為主）：
    cd tests && python -u test_notification_links.py
"""

import hashlib
import os
import sys
import time
from datetime import date, timedelta

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(__file__))
from run_tests import IAM_DIR, TEST_SCHEMA, check, setup_iam_test_schema, teardown_iam_test_schema  # noqa: E402


def test_notification_links():
    database_url = setup_iam_test_schema()
    os.environ["DATABASE_URL"] = database_url
    sys.path.insert(0, str(IAM_DIR))
    import app as iam
    import admin_cli
    import iam.db as iam_db_module

    iam.close_db_pool()
    iam_db_module.DB_SCHEMA = TEST_SCHEMA
    os.environ["DATABASE_URL"] = database_url
    iam_db_module.init_db()
    from iam.config import CRM_PUBLIC_PORT, TODO_PUBLIC_PORT
    from iam.db import db
    from routes.notifications import ensure_calendar_notifications

    secrets_by_client = {"crm": "test-crm-secret", "todo": "test-todo-secret", "unmapped-system": "test-unmapped-secret"}
    admin_cli.create_client("crm", "CRM", secrets_by_client["crm"], ["http://127.0.0.1:5173/auth/callback"])
    admin_cli.create_client("todo", "管理部 TODO", secrets_by_client["todo"], ["http://127.0.0.1:8009/auth/callback"])
    # 還沒登記公開入口對應的新系統：只能維持連到行事曆，不能憑空產生連結
    admin_cli.create_client("unmapped-system", "尚未登記的系統", secrets_by_client["unmapped-system"], ["http://127.0.0.1:9999/auth/callback"])
    admin_cli.create_user("viewer", "一般同仁", "CorrectHorse!2026")
    admin_cli.grant("viewer", "crm", "crm:user")
    admin_cli.grant("viewer", "todo", "TODO:user")
    admin_cli.grant("viewer", "unmapped-system", "unmapped:user")
    with db() as conn:
        viewer_id = str(conn.execute("SELECT id FROM users WHERE username='viewer'").fetchone()["id"])

    today = date.today()
    api = TestClient(iam.app)

    def sync(client, entries):
        response = api.post(
            "/api/client-calendar-sync",
            json={"client_id": client, "client_secret": secrets_by_client[client], "entries": entries},
        )
        assert response.status_code == 200, response.text
        return response.json()

    def entry(ref, title, day, path, done=False):
        return {"ref": ref, "username": "viewer", "title": title, "date": day.isoformat(), "done": done, "path": path}

    sync("crm", [
        entry("todo-1:viewer", "【CRM】待辦：今天要回電", today, "/todos"),
        entry("lead-2:viewer", "【CRM】名單跟進：上週的名單", today - timedelta(days=4), "/leads/22222222-2222-2222-2222-222222222222"),
        entry("customer-3:viewer", "【CRM】客戶跟進：已完成的客戶", today, "/customers/33333333-3333-3333-3333-333333333333", done=True),
    ])
    sync("todo", [entry("card-7:viewer", "撰寫部署手冊", today, "/?board=1&card=7")])
    sync("unmapped-system", [entry("x-1:viewer", "尚未登記的系統的項目", today, "/items/1")])
    # 使用者自己的備忘錄（不是同步來的）
    from iam.calendar_service import create_calendar_event
    start = int(time.mktime(today.timetuple()))
    own_event = create_calendar_event(
        viewer_id, "自己建立的備忘錄", "", "", True, start, start + 86399, "private", None, "red", None,
        status="in_progress", due_on=today, entry_type="memo",
    )

    ensure_calendar_notifications(viewer_id)

    client = TestClient(iam.app)
    raw = "test-session-notification-links"
    now = int(time.time())
    with db() as conn:
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (hashlib.sha256(raw.encode()).hexdigest(), viewer_id, now + 3600, now, now),
        )
    client.cookies.set("iam_session", raw)

    def notification_urls():
        payload = client.get("/api/notifications").json()
        return {item["message"].split("｜")[0]: item["target_url"] for item in payload["notifications"] if item["category"].startswith("calendar_")}

    urls = notification_urls()

    # ── 同步進來的項目：連回來源系統那一筆（依目前的網址與該系統的公開 port 組出完整連結） ──
    check(
        urls.get("【CRM】待辦：今天要回電") == f"http://testserver:{CRM_PUBLIC_PORT}/todos",
        "CRM 的到期通知連回 CRM 的待辦頁，不是行事曆",
    )
    check(
        urls.get("【CRM】名單跟進：上週的名單") == f"http://testserver:{CRM_PUBLIC_PORT}/leads/22222222-2222-2222-2222-222222222222",
        "CRM 的逾期通知連回那一筆名單",
    )
    check(
        urls.get("撰寫部署手冊") == f"http://testserver:{TODO_PUBLIC_PORT}/?board=1&card=7",
        "其他下游系統（管理部 TODO）的到期通知同樣連回來源系統，不是只有 CRM",
    )

    # ── 維持原本行為的情況 ──
    check(
        urls.get("自己建立的備忘錄") == f"/calendar?date={today.isoformat()}&event={own_event}",
        "使用者自己建立的項目，通知仍連到行事曆那一筆",
    )
    check(
        urls.get("尚未登記的系統的項目", "").startswith(f"/calendar?date={today.isoformat()}&event="),
        "來源系統還沒登記公開入口時，維持連到行事曆（不產生會導向未知主機的連結）",
    )
    check("【CRM】客戶跟進：已完成的客戶" not in urls, "已完成的項目不會有到期通知")

    # ── 通知的去重與清理不受影響：再輪詢一次不會多出通知；項目完成後那則提醒被清掉 ──
    ensure_calendar_notifications(viewer_id)
    check(len(client.get("/api/notifications").json()["notifications"]) == len(urls), "重複輪詢只更新同一則通知，不會重複")
    sync("crm", [
        entry("todo-1:viewer", "【CRM】待辦：今天要回電", today, "/todos", done=True),
        entry("lead-2:viewer", "【CRM】名單跟進：上週的名單", today - timedelta(days=4), "/leads/22222222-2222-2222-2222-222222222222"),
        entry("customer-3:viewer", "【CRM】客戶跟進：已完成的客戶", today, "/customers/33333333-3333-3333-3333-333333333333", done=True),
    ])
    after_done = notification_urls()
    check("【CRM】待辦：今天要回電" not in after_done and "【CRM】名單跟進：上週的名單" in after_done, "項目完成後，它的提醒被清掉；其他項目的提醒不受影響")

    # ── 其他來源的通知（下游系統自己建立的）連結照舊 ──
    created = api.post(
        "/internal/notifications",
        json={
            "client_id": "crm", "client_secret": secrets_by_client["crm"], "username": "viewer",
            "external_ref": "order-1", "category": "approval", "title": "訂單待簽核", "message": "請處理訂單",
            "target_path": "/orders/1",
        },
    )
    check(created.status_code == 200, f"下游系統仍可建立自己的通知（{created.text[:80]}）")
    own = next(item for item in client.get("/api/notifications").json()["notifications"] if item["title"] == "訂單待簽核")
    check(own["target_url"] == f"http://testserver:{CRM_PUBLIC_PORT}/orders/1", "下游系統自己建立的通知，連結與以前一樣")

    iam.close_db_pool()
    teardown_iam_test_schema(database_url)


if __name__ == "__main__":
    test_notification_links()
    print("ALL PASS")
