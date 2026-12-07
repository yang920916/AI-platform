"""Phase 2b Slice 2: write_mode/origin_ref assignment on ingest, and the
/v1/admin/collections/.../documents write routes (role gate, proxied-only
precondition, and the reverse-write-proxy call itself -- write_proxy_client's
actual HTTP call is monkeypatched here; its own httpx-facing behavior isn't
re-tested since it's a thin, directly-inspectable client)."""

import time

import backend.collections_repo as collections_repo
import backend.database as database
import backend.session_auth as session_auth
import backend.write_proxy_client as write_proxy_client
from helpers import build_snapshot_payload


def _cookie(roles, username="admin1"):
    return session_auth.sign_data({"username": username, "roles": roles, "exp": int(time.time()) + 3600})


def _push_snapshot(app_client, system, collection_key, origin_ref=None):
    payload = build_snapshot_payload({"a": "內容甲"})
    if origin_ref is not None:
        payload["origin_ref"] = origin_ref
    r = app_client.client.put(
        f"/v1/collections/{collection_key}/snapshots/1", json=payload,
        headers={"X-System-Key": app_client.system_key_header(system)},
    )
    assert r.status_code == 200
    return payload


def test_snapshot_sets_write_mode_proxied_for_meeting_system(app_client):
    _push_snapshot(app_client, "meeting-system", "ws-a", origin_ref="示範")
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, "meeting-system", "ws-a")
    assert row.write_mode == "proxied"
    assert row.origin_ref == "示範"


def test_snapshot_sets_write_mode_native_for_other_systems(app_client):
    _push_snapshot(app_client, "pii-system", "ws-b")
    with database.db() as conn:
        row = collections_repo.get_active_generation_row(conn, "pii-system", "ws-b")
    assert row.write_mode == "native"
    assert row.origin_ref is None


def test_status_endpoint_returns_active_generation(app_client):
    _push_snapshot(app_client, "meeting-system", "ws-status", origin_ref="示範")
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"]))
    r = app_client.client.get("/v1/admin/collections/meeting-system/ws-status/status")
    assert r.status_code == 200
    body = r.json()
    assert body["active_generation"] == 1
    # 長文件地基新增的進度欄位：加欄位不改既有的 active_generation 契約
    assert body["latest_status"] == "ready"
    assert body["progress"] is None


def test_create_document_requires_admin_role(app_client):
    # 這個proxied collection預設visibility_scope='company'，rag:user通過
    # can_view()，只是沒有edit_grant——正確回應是403（看得到但不能編輯），
    # 不是401（401是根本沒有rag:user/rag:admin角色）。
    _push_snapshot(app_client, "meeting-system", "ws-c", origin_ref="示範")
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"]))
    r = app_client.client.post(
        "/v1/admin/collections/meeting-system/ws-c/documents",
        json={"category": "glossary", "term": "x", "definition": "y", "confidence": "高", "status": "active", "reviewer_note": ""},
    )
    assert r.status_code == 403


def test_create_document_rejects_non_proxied_collection(app_client):
    _push_snapshot(app_client, "pii-system", "ws-d")
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"]))
    r = app_client.client.post(
        "/v1/admin/collections/pii-system/ws-d/documents",
        json={"category": "glossary", "term": "x", "definition": "y", "confidence": "高", "status": "active", "reviewer_note": ""},
    )
    assert r.status_code == 400


def test_create_document_rejects_unknown_collection(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"]))
    r = app_client.client.post(
        "/v1/admin/collections/meeting-system/never-created/documents",
        json={"category": "glossary", "term": "x", "definition": "y", "confidence": "高", "status": "active", "reviewer_note": ""},
    )
    assert r.status_code == 404


def test_create_document_calls_write_proxy_with_acting_admin_and_returns_generation(app_client, monkeypatch):
    _push_snapshot(app_client, "meeting-system", "ws-e", origin_ref="示範")
    captured = {}

    def fake_create(system, origin_ref, body):
        captured["args"] = (system, origin_ref, body)
        return True, 7, "✅ 已新增知識：「測試」"

    monkeypatch.setattr(write_proxy_client, "create", fake_create)
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], username="admin1"))

    r = app_client.client.post(
        "/v1/admin/collections/meeting-system/ws-e/documents",
        json={"category": "glossary", "term": "測試", "definition": "說明", "confidence": "高", "status": "active", "reviewer_note": "備註"},
    )
    assert r.status_code == 200
    assert r.json() == {"generation": 7, "message": "✅ 已新增知識：「測試」"}

    system, origin_ref, body = captured["args"]
    assert system == "meeting-system"
    assert origin_ref == "示範"
    assert body == {
        "category": "glossary", "term": "測試", "definition": "說明", "confidence": "高",
        "status": "active", "reviewer_note": "備註", "acting_admin": "admin1",
    }


def test_update_document_forwards_external_ref(app_client, monkeypatch):
    _push_snapshot(app_client, "meeting-system", "ws-f", origin_ref="示範")
    captured = {}

    def fake_update(system, origin_ref, external_ref, body):
        captured["args"] = (system, origin_ref, external_ref, body)
        return True, 3, "✅ 已儲存：測試"

    monkeypatch.setattr(write_proxy_client, "update", fake_update)
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"]))

    r = app_client.client.patch(
        "/v1/admin/collections/meeting-system/ws-f/documents/rec-123",
        json={"category": "glossary", "term": "測試", "definition": "說明", "confidence": "高", "status": "active", "reviewer_note": ""},
    )
    assert r.status_code == 200
    assert r.json() == {"generation": 3, "message": "✅ 已儲存：測試"}
    assert captured["args"][2] == "rec-123"


def test_delete_document_forwards_acting_admin(app_client, monkeypatch):
    _push_snapshot(app_client, "meeting-system", "ws-g", origin_ref="示範")
    captured = {}

    def fake_delete(system, origin_ref, external_ref, body):
        captured["args"] = (system, origin_ref, external_ref, body)
        return True, 4, "✅ 已刪除：測試"

    monkeypatch.setattr(write_proxy_client, "delete", fake_delete)
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], username="deleter1"))

    r = app_client.client.delete("/v1/admin/collections/meeting-system/ws-g/documents/rec-456")
    assert r.status_code == 200
    assert r.json() == {"generation": 4, "message": "✅ 已刪除：測試"}
    assert captured["args"] == ("meeting-system", "示範", "rec-456", {"acting_admin": "deleter1"})


def test_write_proxy_failure_surfaces_as_502(app_client, monkeypatch):
    _push_snapshot(app_client, "meeting-system", "ws-h", origin_ref="示範")
    monkeypatch.setattr(
        write_proxy_client, "create",
        lambda *a, **k: (False, None, "無法連線到來源系統：模擬逾時"),
    )
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"]))

    r = app_client.client.post(
        "/v1/admin/collections/meeting-system/ws-h/documents",
        json={"category": "glossary", "term": "x", "definition": "y", "confidence": "高", "status": "active", "reviewer_note": ""},
    )
    assert r.status_code == 502
    assert "模擬逾時" in r.json()["detail"]
