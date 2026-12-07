"""管理部 TODO 當 RAG 的來源系統：認得 TODO 的系統金鑰、知識庫正本在 TODO（代理寫入）、第一次推送就先鎖住（只有管理者看得到，
放進資料夾並設好權限之前不會被其他人看到），以及反向寫入代理會呼叫回 TODO 的內部 API。"""

import time

import backend.collections_repo as collections_repo
import backend.database as database
import backend.session_auth as session_auth
from helpers import build_snapshot_payload


def _cookie(roles, username="admin1", department=None):
    payload = {"username": username, "roles": roles, "exp": int(time.time()) + 3600}
    if department:
        payload["department"] = department
    return session_auth.sign_data(payload)


def _push(app_client, key, origin_ref="todo-management", generation=1, documents=None):
    payload = build_snapshot_payload(documents or {"K1": "系統甲目前狀態：已上線"})
    payload["origin_ref"] = origin_ref
    response = app_client.client.put(
        f"/v1/collections/{key}/snapshots/{generation}", json=payload, headers={"X-System-Key": app_client.system_key_header("todo")},
    )
    assert response.status_code == 200, response.text
    return response


def test_todo_system_key_is_recognised_and_its_collection_is_proxied(app_client):
    _push(app_client, "todo-mgmt")
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, "todo", "todo-mgmt")
    assert row.write_mode == "proxied" and row.origin_ref == "todo-management"


def test_a_new_todo_collection_is_locked_until_an_admin_opens_it(app_client):
    _push(app_client, "todo-mgmt")
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, "todo", "todo-mgmt")
        clients = collections_repo.list_collection_clients(conn, row.id)
        context = collections_repo.get_collection_permission_context(conn, "todo", "todo-mgmt", "u1", ["管理部"])
    assert row.visibility_scope == "restricted", "第一次推送就鎖住，不是預設的全公司可見"
    assert [client.client_system for client in clients] == ["todo"], "TODO 仍可查詢自己的知識庫（使用者看不看得到另外由權限決定）"
    assert context.department_matches is False or not context.department_matches, "沒有任何部門被授權"

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department="管理部"))
    listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert [item for item in listing if item["system"] == "todo"] == [], "沒有權限的一般 rag 使用者連清單都看不到"
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], username="root"))
    listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    mine = [item for item in listing if item["system"] == "todo"]
    assert len(mine) == 1 and mine[0]["visibility_scope"] == "restricted" and mine[0]["folder_id"] is None, "不放進任何預設資料夾；管理者看得到"


def test_a_later_push_never_reopens_a_collection_the_admin_opened(app_client):
    _push(app_client, "todo-mgmt")
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], username="root"))
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, "todo", "todo-mgmt")
        collections_repo.set_visibility_scope(conn, row.id, "company")
    _push(app_client, "todo-mgmt", generation=2, documents={"K1": "系統甲目前狀態：已上線", "K2": "新增一條"})
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, "todo", "todo-mgmt")
    assert row.visibility_scope == "company", "只有第一次建立時鎖住；管理者設定的範圍之後不會被推送改回去"


def test_meeting_collections_are_unchanged(app_client):
    payload = build_snapshot_payload({"a": "內容甲"})
    payload["origin_ref"] = "示範"
    app_client.client.put("/v1/collections/ws-a/snapshots/1", json=payload, headers={"X-System-Key": app_client.system_key_header("meeting-system")})
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, "meeting-system", "ws-a")
    assert row.visibility_scope == "company" and row.write_mode == "proxied", "會議系統的行為不變"


def test_write_proxy_targets_include_todo_with_its_own_key(monkeypatch):
    import importlib

    import backend.config as config

    monkeypatch.setenv("TODO_KNOWLEDGE_WRITE_API_KEY", "todo-write-key")
    monkeypatch.setenv("TODO_SYSTEM_INTERNAL_URL", "http://todo-system:8009/")
    monkeypatch.setenv("RAG_TODO_SYSTEM_KEY", "todo-system-key")
    importlib.reload(config)
    try:
        target = config.config.write_proxy_targets["todo"]
        assert target == {"base_url": "http://todo-system:8009", "api_key": "todo-write-key", "knowledge_api_prefix": "/internal/knowledge"}
        assert config.config.system_api_keys["todo"] == "todo-system-key"
        monkeypatch.delenv("TODO_KNOWLEDGE_WRITE_API_KEY")
        importlib.reload(config)
        assert "todo" not in config.config.write_proxy_targets, "沒設定金鑰就不能代理寫入"
    finally:
        monkeypatch.undo()
        importlib.reload(config)
