"""RAG知識庫部門權限管理企劃書 V0.4 §五：GET/PUT permissions、view-grants、
edit-grants這幾支新路由本身的行為，以及多部門授權「命中任一筆就通過」的
SQL層級行為（這是permissions.py的predicate之前、EXISTS子查詢本身要驗證
對的地方，見test_permissions.py自己的範圍說明）。"""

import time

import backend.iam_directory_client as iam_directory_client
import backend.session_auth as session_auth


def _cookie(roles, username="user1", subject_id="user1-sub", department=None):
    return session_auth.sign_data({
        "subject_id": subject_id, "username": username, "department": department,
        "roles": roles, "exp": int(time.time()) + 3600,
    })


def _as_admin(app_client, subject_id="admin1-sub"):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], username="admin1", subject_id=subject_id))


def test_permission_routes_require_admin_role(app_client):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"]))
    base = "/v1/admin/collections/rag-system/faq"
    assert app_client.client.get(f"{base}/permissions").status_code == 401
    assert app_client.client.put(f"{base}/permissions", json={"visibility_scope": "company"}).status_code == 401
    assert app_client.client.post(f"{base}/view-grants", json={"subject_id": "x", "grant_type": "allow"}).status_code == 401
    assert app_client.client.delete(f"{base}/view-grants/x").status_code == 401
    assert app_client.client.post(f"{base}/edit-grants", json={"subject_id": "x"}).status_code == 401
    assert app_client.client.delete(f"{base}/edit-grants/x").status_code == 401
    assert app_client.client.get("/v1/admin/directory/users").status_code == 401


def test_put_permissions_batch_overwrite_semantics(app_client):
    """PUT是整批覆蓋，不是逐一增減——設restricted+2個部門存進去再讀回來，
    切回company要把部門清單清空（不是保留著沒用到）。"""
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    base = "/v1/admin/collections/rag-system/faq/permissions"

    put_result = app_client.client.put(base, json={"visibility_scope": "restricted", "departments": ["業務部", "行銷課"]})
    assert put_result.status_code == 200
    got = app_client.client.get(base).json()
    assert got["visibility_scope"] == "restricted"
    assert sorted(got["departments"]) == ["業務部", "行銷課"]

    app_client.client.put(base, json={"visibility_scope": "company"})
    got_after = app_client.client.get(base).json()
    assert got_after["visibility_scope"] == "company"
    assert got_after["departments"] == []


def test_put_permissions_rejects_invalid_visibility_scope(app_client):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    r = app_client.client.put(
        "/v1/admin/collections/rag-system/faq/permissions",
        json={"visibility_scope": "not-a-real-scope"},
    )
    assert r.status_code == 400


def test_department_grant_matches_any_of_multiple_departments(app_client):
    """「部分部門」情境：一個collection同時勾多個部門，使用者的department
    命中其中任一筆就看得到，不需要全部命中。"""
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    app_client.client.put(
        "/v1/admin/collections/rag-system/faq/permissions",
        json={"visibility_scope": "restricted", "departments": ["董事長室", "總經理室", "業務部"]},
    )

    for matching_department in ("董事長室", "總經理室", "業務部"):
        app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department=matching_department))
        listing = app_client.client.get("/v1/admin/collections").json()["collections"]
        assert any(c["collection_key"] == "faq" for c in listing), f"department={matching_department} 應該看得到"

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department="研發課"))
    listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert not any(c["collection_key"] == "faq" for c in listing)


def test_view_grant_add_and_remove(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    app_client.client.put("/v1/admin/collections/rag-system/faq/permissions", json={"visibility_scope": "restricted", "departments": []})
    base = "/v1/admin/collections/rag-system/faq"

    monkeypatch.setattr(iam_directory_client, "list_client_users", lambda: [
        {"sub": "chairman-sub", "preferred_username": "chairman", "department": "董事長室"},
    ])

    add_result = app_client.client.post(f"{base}/view-grants", json={"subject_id": "chairman-sub", "grant_type": "allow"})
    assert add_result.status_code == 200
    assert add_result.json()["username"] == "chairman"

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], subject_id="chairman-sub", department="董事長室"))
    listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert any(c["collection_key"] == "faq" for c in listing)

    _as_admin(app_client)
    remove_result = app_client.client.delete(f"{base}/view-grants/chairman-sub")
    assert remove_result.status_code == 200

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], subject_id="chairman-sub", department="董事長室"))
    listing_after = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert not any(c["collection_key"] == "faq" for c in listing_after)


def test_edit_grant_add_auto_grants_view_when_missing(app_client, monkeypatch):
    """授予編輯權時，如果目標使用者依部門判斷還看不到這個collection，要
    自動補一筆view allow——不能用API直接做出「能編輯但看不到」的矛盾狀態。"""
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    app_client.client.put("/v1/admin/collections/rag-system/faq/permissions", json={"visibility_scope": "restricted", "departments": ["業務部"]})
    base = "/v1/admin/collections/rag-system/faq"

    monkeypatch.setattr(iam_directory_client, "list_client_users", lambda: [
        {"sub": "editor-sub", "preferred_username": "editor1", "department": "行銷課"},
    ])

    add_result = app_client.client.post(f"{base}/edit-grants", json={"subject_id": "editor-sub"})
    assert add_result.status_code == 200

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], subject_id="editor-sub", department="行銷課"))
    assert app_client.client.get(f"{base}/documents").status_code == 200
    assert app_client.client.post(f"{base}/documents", json={"title": "x", "body": "y"}).status_code == 200


def test_directory_users_returns_departments_and_user_picker_data(app_client, monkeypatch):
    _as_admin(app_client)
    monkeypatch.setattr(iam_directory_client, "list_client_users", lambda: [
        {"sub": "a", "preferred_username": "alice", "name": "Alice", "department": "業務部"},
        {"sub": "b", "preferred_username": "bob", "name": "Bob", "department": "行銷課"},
        {"sub": "c", "preferred_username": "carol", "name": "Carol", "department": "業務部"},
    ])
    result = app_client.client.get("/v1/admin/directory/users").json()
    assert sorted(result["departments"]) == ["業務部", "行銷課"]
    assert len(result["users"]) == 3
    assert {"subject_id": "a", "username": "alice", "name": "Alice", "department": "業務部"} in result["users"]
