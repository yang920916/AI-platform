"""一般使用者（只有 rag:user、沒有任何個別編輯授權、也沒有資料夾維護權）可以看全公司的知識庫，
但不能新增、修改、刪除知識內容，也不能動權限、資料夾或對系統開放的設定。
RAG 內自建與會議同步的兩種知識庫、頂層與資料夾底下，每一條寫入路由都試一次；全部走真正的路由與真正的資料庫。"""

import time

import backend.session_auth as session_auth
import backend.write_proxy_client as write_proxy_client
from helpers import build_snapshot_payload


def _cookie(roles, subject_id, username):
    return session_auth.sign_data({
        "subject_id": subject_id, "username": username, "department": "業務部", "department_path": ["業務部"],
        "roles": roles, "exp": int(time.time()) + 3600,
    })


def _as_admin(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], "admin-sub", "admin"))


def _as_plain_user(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], "plain-sub", "plain"))


def _setup(app_client):
    """全公司可見的資料夾與知識庫：RAG 內自建一個（放在資料夾底下）、會議同步一個（未分類）。"""
    _as_admin(app_client)
    folder = app_client.client.post("/v1/admin/folders", json={"name": "公開資料夾"}).json()["id"]
    assert app_client.client.put(
        f"/v1/admin/folders/{folder}/permissions", json={"visibility_scope": "company"},
    ).status_code == 200
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": "faq", "folder_id": folder}).status_code == 200
    assert app_client.client.put(
        "/v1/admin/collections/rag-system/faq/permissions", json={"visibility_scope": "company"},
    ).status_code == 200
    assert app_client.client.post(
        "/v1/admin/collections/rag-system/faq/documents", json={"title": "請假辦法", "body": "三天以上需主管核准"},
    ).status_code == 200
    pushed = app_client.client.put(
        "/v1/collections/ws-meeting/snapshots/1",
        json={**build_snapshot_payload({"a": "內容甲"}), "origin_ref": "示範"},
        headers={"X-System-Key": app_client.system_key_header("meeting-system")},
    )
    assert pushed.status_code == 200, pushed.text
    return folder


def _snapshot(app_client):
    """知識庫與文件的現況，用來證明被拒絕的寫入沒有改到任何東西。"""
    collections = app_client.client.get("/v1/admin/collections").json()["collections"]
    documents = app_client.client.get("/v1/admin/collections/rag-system/faq/documents").json()["documents"]
    return (
        sorted((c["system"], c["collection_key"], c["active_generation"], c["visibility_scope"]) for c in collections),
        sorted((d["external_ref"], d["content"]) for d in documents),
    )


def test_plain_rag_user_can_read_but_every_write_route_is_refused(app_client, monkeypatch):
    folder = _setup(app_client)
    _as_admin(app_client)
    before = _snapshot(app_client)
    ref = app_client.client.get("/v1/admin/collections/rag-system/faq/documents").json()["documents"][0]["external_ref"]

    # 會議同步的知識庫在被拒絕時絕不能碰到來源系統
    def _must_not_reach_the_source_system(*args, **kwargs):
        raise AssertionError("一般使用者的寫入不該走到來源系統")
    for name in ("create", "update", "delete"):
        monkeypatch.setattr(write_proxy_client, name, _must_not_reach_the_source_system)

    _as_plain_user(app_client)
    api = app_client.client

    # 看：清單與文件內容都看得到，但每一個都標示不能編輯
    listing = api.get("/v1/admin/collections").json()
    assert {(c["collection_key"], c["can_edit"]) for c in listing["collections"]} == {("faq", False), ("ws-meeting", False)}
    assert api.get("/v1/admin/collections/rag-system/faq/documents").status_code == 200

    native = "/v1/admin/collections/rag-system/faq"
    proxied = "/v1/admin/collections/meeting-system/ws-meeting"
    document = {"title": "改過的", "body": "改過的內容"}
    term = {"category": "glossary", "term": "新詞", "definition": "說明", "confidence": "人工確認", "status": "active"}
    forbidden = [   # 看得到、但沒有編輯權：403
        api.post(f"{native}/documents", json=document),
        api.patch(f"{native}/documents/{ref}", json=document),
        api.delete(f"{native}/documents/{ref}"),
        api.post(f"{native}/documents/bulk", json={"documents": [document]}),
        api.post(f"{proxied}/documents", json=term),
        api.patch(f"{proxied}/documents/a", json=term),
        api.delete(f"{proxied}/documents/a"),
        api.post("/v1/admin/collections", json={"collection_key": "mine", "folder_id": folder}),
        api.post("/v1/admin/folders", json={"name": "我的子資料夾", "parent_id": folder}),
        api.post("/v1/admin/documents/extract?filename=a.txt", content=b"abc"),
    ]
    assert [r.status_code for r in forbidden] == [403] * len(forbidden), [r.text for r in forbidden]

    admin_only = [  # 權限、資料夾結構、對系統開放：只有 RAG 管理者，401
        api.post("/v1/admin/collections", json={"collection_key": "loose"}),
        api.post("/v1/admin/folders", json={"name": "頂層"}),
        api.patch(f"/v1/admin/folders/{folder}", json={"name": "改名"}),
        api.delete(f"/v1/admin/folders/{folder}"),
        api.get(f"/v1/admin/folders/{folder}/permissions"),
        api.put(f"/v1/admin/folders/{folder}/permissions", json={"visibility_scope": "restricted", "departments": ["業務部"]}),
        api.put(f"/v1/admin/folders/{folder}/edit-departments", json={"departments": ["業務部"]}),
        api.post(f"/v1/admin/folders/{folder}/edit-grants", json={"subject_id": "plain-sub"}),
        api.post("/v1/admin/folders/from-departments", json={"grant_edit": True}),
        api.get(f"{native}/permissions"),
        api.put(f"{native}/permissions", json={"visibility_scope": "restricted", "departments": []}),
        api.post(f"{native}/view-grants", json={"subject_id": "plain-sub", "grant_type": "allow"}),
        api.post(f"{native}/edit-grants", json={"subject_id": "plain-sub"}),
        api.put(f"{native}/folder", json={"folder_id": None}),
        api.get(f"{native}/clients"),
        api.post(f"{native}/clients", json={"client_system": "meeting-system"}),
        api.delete(f"{native}/clients/meeting-system"),
        api.get("/v1/admin/directory/users"),
    ]
    assert [r.status_code for r in admin_only] == [401] * len(admin_only), [r.text for r in admin_only]

    # 被拒絕的寫入沒有改到任何東西
    _as_admin(app_client)
    assert _snapshot(app_client) == before
