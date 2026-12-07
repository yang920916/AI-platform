"""Phase 4 §6.7: every /v1/me/*/query call writes exactly one
query_audit_log row, with the right decision for each outcome, and the
recorded fields never include chunk content or the bearer token."""

import time

import psycopg2.extras

import backend.collections_repo as collections_repo
import backend.database as database
import backend.session_auth as session_auth
import backend.user_assertion_auth as user_assertion_auth


def _as_admin(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, session_auth.sign_data({
        "subject_id": "admin1-sub", "username": "admin1", "roles": ["rag:admin"], "exp": int(time.time()) + 3600,
    }))


def _me_headers(monkeypatch, app_client, subject_id, department, client_system="meeting-system"):
    monkeypatch.setattr(user_assertion_auth, "verify_user_assertion", lambda token: {
        "sub": subject_id, "azp": client_system, "department": department, "roles": ["rag:user"],
    })
    return {"Authorization": "Bearer fake", "X-System-Key": app_client.system_key_header(client_system)}


def _audit_rows():
    with database.db() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM query_audit_log ORDER BY id")
            return [dict(row) for row in cur.fetchall()]


def test_denied_client_is_logged(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "noclient"})
    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, "rag-system", "noclient")

    headers = _me_headers(monkeypatch, app_client, "u1", None)
    app_client.client.post(
        f"/v1/me/collections/{collection.id}/query", json={"query_text": "機密內容test"}, headers=headers,
    )

    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["decision"] == "denied_client"
    assert rows[0]["subject_id"] == "u1"
    assert "機密內容" not in str(rows[0])


def test_denied_acl_is_logged(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "restricted"})
    app_client.client.put(
        "/v1/admin/collections/rag-system/restricted/permissions",
        json={"visibility_scope": "restricted", "departments": ["業務部"]},
    )
    app_client.client.post("/v1/admin/collections/rag-system/restricted/clients", json={"client_system": "meeting-system"})
    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, "rag-system", "restricted")

    headers = _me_headers(monkeypatch, app_client, "u1", "行銷課")
    app_client.client.post(f"/v1/me/collections/{collection.id}/query", json={"query_text": "hi"}, headers=headers)

    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["decision"] == "denied_acl"


def test_not_ready_is_logged(app_client, monkeypatch):
    with database.db() as conn:
        collection = collections_repo.get_or_create_collection(conn, "rag-system", "pending", write_mode="native")
        collections_repo.ensure_collection_client(conn, collection.id, "meeting-system", granted_by="test")

    headers = _me_headers(monkeypatch, app_client, "u1", None)
    app_client.client.post(f"/v1/me/collections/{collection.id}/query", json={"query_text": "hi"}, headers=headers)

    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["decision"] == "not_ready"
    assert rows[0]["match_count"] is None


def test_allowed_is_logged_with_match_count(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "allowed-ws"})
    app_client.client.post(
        "/v1/admin/collections/rag-system/allowed-ws/documents", json={"title": "x", "body": "一些內容"},
    )
    app_client.client.post("/v1/admin/collections/rag-system/allowed-ws/clients", json={"client_system": "meeting-system"})
    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, "rag-system", "allowed-ws")

    headers = _me_headers(monkeypatch, app_client, "u1", None)
    r = app_client.client.post(
        f"/v1/me/collections/{collection.id}/query", json={"query_text": "一些內容"}, headers=headers,
    )
    assert r.status_code == 200
    assert r.json()["state"] == "ok"

    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["decision"] == "allowed"
    assert rows[0]["match_count"] == 1
    assert "一些內容" not in str(rows[0])
