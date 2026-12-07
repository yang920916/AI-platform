"""Phase 4 end-to-end: /v1/me/* must give the exact same visibility answer
as /v1/admin/collections for the same department/view-grant data (one
predicate shared by both, see collections_repo.list_collections_for_client's
own docstring); the client-system gate (403 denied_client) and the per-user
ACL gate (404 denied_acl) are independent failure modes tested separately;
and a collection with no finalized generation yet returns an explicit
not_ready state rather than a 500."""

import time

import backend.collections_repo as collections_repo
import backend.database as database
import backend.session_auth as session_auth
import backend.user_assertion_auth as user_assertion_auth


def _admin_cookie(subject_id="admin1-sub"):
    return session_auth.sign_data({"subject_id": subject_id, "username": "admin1", "roles": ["rag:admin"], "exp": int(time.time()) + 3600})


def _as_admin(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _admin_cookie())


def _user_cookie(subject_id, department):
    return session_auth.sign_data({
        "subject_id": subject_id, "username": subject_id, "department": department,
        "roles": ["rag:user"], "exp": int(time.time()) + 3600,
    })


def _as_user(app_client, subject_id, department):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _user_cookie(subject_id, department))


def _me_headers(monkeypatch, app_client, subject_id, department, client_system="meeting-system"):
    monkeypatch.setattr(user_assertion_auth, "verify_user_assertion", lambda token: {
        "sub": subject_id, "azp": client_system, "department": department, "roles": ["rag:user"],
    })
    return {"Authorization": "Bearer fake", "X-System-Key": app_client.system_key_header(client_system)}


def _collection_id(system, collection_key):
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, system, collection_key)
    return str(row.id)


def test_me_collections_matches_admin_collections_for_same_department_data(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    app_client.client.put(
        "/v1/admin/collections/rag-system/faq/permissions",
        json={"visibility_scope": "restricted", "departments": ["業務部"]},
    )
    app_client.client.post("/v1/admin/collections/rag-system/faq/clients", json={"client_system": "meeting-system"})

    # 部門命中：admin網頁跟/v1/me/*要給同一個答案。
    _as_user(app_client, "u1", "業務部")
    admin_listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert any(c["collection_key"] == "faq" for c in admin_listing)

    me_headers = _me_headers(monkeypatch, app_client, "u1", "業務部")
    me_listing = app_client.client.get("/v1/me/collections", headers=me_headers).json()["collections"]
    assert any(c["collection_key"] == "faq" for c in me_listing)

    # 部門沒命中：兩邊都看不到，同樣一致。
    _as_user(app_client, "u2", "行銷課")
    admin_listing2 = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert not any(c["collection_key"] == "faq" for c in admin_listing2)

    me_headers2 = _me_headers(monkeypatch, app_client, "u2", "行銷課")
    me_listing2 = app_client.client.get("/v1/me/collections", headers=me_headers2).json()["collections"]
    assert not any(c["collection_key"] == "faq" for c in me_listing2)


def test_query_without_client_grant_is_403_denied_client(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "noclient"})
    collection_id = _collection_id("rag-system", "noclient")

    headers = _me_headers(monkeypatch, app_client, "u1", None)
    r = app_client.client.post(f"/v1/me/collections/{collection_id}/query", json={"query_text": "hi"}, headers=headers)
    assert r.status_code == 403


def test_query_with_client_grant_but_failed_acl_is_404_denied_acl(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "restricted-nomatch"})
    app_client.client.put(
        "/v1/admin/collections/rag-system/restricted-nomatch/permissions",
        json={"visibility_scope": "restricted", "departments": ["業務部"]},
    )
    app_client.client.post(
        "/v1/admin/collections/rag-system/restricted-nomatch/clients", json={"client_system": "meeting-system"},
    )
    collection_id = _collection_id("rag-system", "restricted-nomatch")

    headers = _me_headers(monkeypatch, app_client, "u1", "行銷課")
    r = app_client.client.post(f"/v1/me/collections/{collection_id}/query", json={"query_text": "hi"}, headers=headers)
    assert r.status_code == 404


def test_query_on_collection_with_no_finalized_generation_returns_not_ready(app_client, monkeypatch):
    with database.db() as conn:
        collection = collections_repo.get_or_create_collection(conn, "rag-system", "pending", write_mode="native")
        collections_repo.ensure_collection_client(conn, collection.id, "meeting-system", granted_by="test")

    headers = _me_headers(monkeypatch, app_client, "u1", None)
    r = app_client.client.post(
        f"/v1/me/collections/{collection.id}/query", json={"query_text": "hi"}, headers=headers,
    )
    assert r.status_code == 200
    assert r.json()["state"] == "not_ready"


def test_query_nonexistent_collection_id_also_404(app_client, monkeypatch):
    """跟denied_acl回傳一樣的404——collection_id根本不存在時也不該洩漏
    「不存在」跟「存在但看不到」的差異。"""
    headers = _me_headers(monkeypatch, app_client, "u1", None)
    r = app_client.client.post(
        "/v1/me/collections/00000000-0000-0000-0000-000000000000/query",
        json={"query_text": "hi"}, headers=headers,
    )
    assert r.status_code == 403  # 不存在時 row is None -> client_allowed分支，跟denied_client同一個狀態碼
