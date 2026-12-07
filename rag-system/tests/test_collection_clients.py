"""Phase 4 §3.5: collection_clients CRUD (admin routes) plus the
first-mirror auto-grant behavior in snapshot_service.ingest_snapshot --
granted once on first creation, never re-granted on later pushes (so an
admin's manual revoke sticks), and never granted for native collections."""

import time

import backend.collections_repo as collections_repo
import backend.database as database
import backend.session_auth as session_auth
import backend.user_assertion_auth as user_assertion_auth
from helpers import build_snapshot_payload


def _cookie(roles, username="user1", subject_id="user1-sub", department=None):
    return session_auth.sign_data({
        "subject_id": subject_id, "username": username, "department": department,
        "roles": roles, "exp": int(time.time()) + 3600,
    })


def _as_admin(app_client, subject_id="admin1-sub"):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], username="admin1", subject_id=subject_id))


def _push_snapshot(app_client, system, collection_key, generation=1, origin_ref=None):
    payload = build_snapshot_payload({"a": "內容甲"})
    if origin_ref is not None:
        payload["origin_ref"] = origin_ref
    r = app_client.client.put(
        f"/v1/collections/{collection_key}/snapshots/{generation}", json=payload,
        headers={"X-System-Key": app_client.system_key_header(system)},
    )
    assert r.status_code == 200


def _me_headers(monkeypatch, subject_id, department, roles, client_system="meeting-system", app_client=None):
    monkeypatch.setattr(user_assertion_auth, "verify_user_assertion", lambda token: {
        "sub": subject_id, "azp": client_system, "department": department, "roles": roles,
    })
    return {"Authorization": "Bearer fake-assertion", "X-System-Key": app_client.system_key_header(client_system)}


def test_client_crud_routes_require_admin_role(app_client):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"]))
    base = "/v1/admin/collections/rag-system/faq"
    assert app_client.client.get(f"{base}/clients").status_code == 401
    assert app_client.client.post(f"{base}/clients", json={"client_system": "meeting-system"}).status_code == 401
    assert app_client.client.delete(f"{base}/clients/meeting-system").status_code == 401


def test_native_collection_has_no_client_until_granted_then_revocable(app_client, monkeypatch):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    base = "/v1/admin/collections/rag-system/faq"

    assert app_client.client.get(f"{base}/clients").json()["clients"] == []

    headers = _me_headers(monkeypatch, "u1", None, ["rag:user"], app_client=app_client)
    listing = app_client.client.get("/v1/me/collections", headers=headers).json()
    assert not any(c["collection_key"] == "faq" for c in listing["collections"])

    add_result = app_client.client.post(f"{base}/clients", json={"client_system": "meeting-system"})
    assert add_result.status_code == 200
    listing = app_client.client.get("/v1/me/collections", headers=headers).json()
    assert any(c["collection_key"] == "faq" for c in listing["collections"])

    remove_result = app_client.client.delete(f"{base}/clients/meeting-system")
    assert remove_result.status_code == 200
    listing = app_client.client.get("/v1/me/collections", headers=headers).json()
    assert not any(c["collection_key"] == "faq" for c in listing["collections"])


def test_client_listing_names_every_connectable_system_and_whether_it_is_connected(app_client, monkeypatch):
    """「對系統開放」的畫面要列出所有可以接入的系統，並標示金鑰有沒有設定（沒設定就算開放也查不到）。"""
    import backend.routes_admin as routes_admin

    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    base = "/v1/admin/collections/rag-system/faq"

    listing = app_client.client.get(f"{base}/clients").json()
    by_name = {item["client_system"]: item["connected"] for item in listing["available_systems"]}
    assert by_name == {"meeting-system": True, "pii-system": True, "todo": True}

    # 其中一個系統沒有設定金鑰：照樣列出，只是標示尚未接上
    monkeypatch.setitem(routes_admin.config.system_api_keys, "pii-system", "")
    by_name = {item["client_system"]: item["connected"] for item in app_client.client.get(f"{base}/clients").json()["available_systems"]}
    assert by_name["pii-system"] is False and by_name["meeting-system"] is True

    # 開放之後，已開放的系統出現在 clients，available_systems 不受影響
    app_client.client.post(f"{base}/clients", json={"client_system": "meeting-system"})
    listing = app_client.client.get(f"{base}/clients").json()
    assert [item["client_system"] for item in listing["clients"]] == ["meeting-system"]
    assert len(listing["available_systems"]) == 3


def test_proxied_first_push_auto_grants_meeting_system(app_client):
    _push_snapshot(app_client, "meeting-system", "ws-auto", origin_ref="示範")
    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, "meeting-system", "ws-auto")
        clients = collections_repo.list_collection_clients(conn, collection.id)
    assert [c.client_system for c in clients] == ["meeting-system"]
    assert clients[0].granted_by == "system:auto_mirror"


def test_proxied_second_push_does_not_duplicate_client_grant(app_client):
    _push_snapshot(app_client, "meeting-system", "ws-dup", generation=1, origin_ref="示範")
    payload = build_snapshot_payload({"a": "內容甲", "b": "內容乙"})
    app_client.client.put(
        "/v1/collections/ws-dup/snapshots/2", json=payload,
        headers={"X-System-Key": app_client.system_key_header("meeting-system")},
    )
    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, "meeting-system", "ws-dup")
        clients = collections_repo.list_collection_clients(conn, collection.id)
    assert len(clients) == 1


def test_manual_revoke_after_first_push_is_not_restored_by_later_push(app_client):
    """這個測試證明「只在首次建立時自動授予」這個關鍵判斷真的生效：管理者
    撤銷之後，使用者編輯知識觸發的下一次推送不會悄悄把授權復原。"""
    _push_snapshot(app_client, "meeting-system", "ws-revoke", generation=1, origin_ref="示範")
    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, "meeting-system", "ws-revoke")
        collections_repo.remove_collection_client(conn, collection.id, "meeting-system")

    payload = build_snapshot_payload({"a": "內容甲", "b": "內容乙"})
    app_client.client.put(
        "/v1/collections/ws-revoke/snapshots/2", json=payload,
        headers={"X-System-Key": app_client.system_key_header("meeting-system")},
    )
    with database.db() as conn:
        clients = collections_repo.list_collection_clients(conn, collection.id)
    assert clients == []


def test_native_collection_creation_does_not_auto_grant_any_client(app_client):
    """native collection走create_collection（Phase 2b Slice 3），不是
    ingest_snapshot，所以根本不會經過自動授予那段邏輯；這裡額外用system-key
    推送一筆native的collection(非meeting-system來源)確認也不會觸發。"""
    _push_snapshot(app_client, "pii-system", "native-ws", origin_ref=None)
    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, "pii-system", "native-ws")
        clients = collections_repo.list_collection_clients(conn, collection.id)
    assert clients == []
