"""Phase 2b Slice 3: write_mode='native' collections -- rag-system is its
own source of truth here (no external system involved), reached through the
same /v1/admin/collections/... routes as proxied collections, just with a
{title, body} request shape instead of meeting-system's
{category,term,definition,confidence,status,reviewer_note}."""

import time

import backend.session_auth as session_auth


def _cookie(roles, username="admin1"):
    return session_auth.sign_data({"username": username, "roles": roles, "exp": int(time.time()) + 3600})


def _as_admin(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"]))


def test_create_collection_requires_admin_role(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"]))
    r = app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    assert r.status_code == 401


def test_create_collection_starts_empty_at_generation_one(app_client):
    _as_admin(app_client)
    r = app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    assert r.status_code == 200
    assert r.json() == {"generation": 1, "collection_key": "faq"}

    listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    row = next(c for c in listing if c["collection_key"] == "faq")
    assert row["system"] == "rag-system"
    assert row["write_mode"] == "native"
    assert row["active_generation"] == 1
    assert row["latest_document_count"] == 0


def test_create_collection_rejects_duplicate_key(app_client):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    r = app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    assert r.status_code == 400
    assert "已經存在" in r.json()["detail"]


def test_create_collection_rejects_blank_key(app_client):
    _as_admin(app_client)
    r = app_client.client.post("/v1/admin/collections", json={"collection_key": "  "})
    assert r.status_code == 400


def test_native_document_crud_round_trip(app_client):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    base = "/v1/admin/collections/rag-system/faq/documents"

    create = app_client.client.post(base, json={"title": "退貨政策", "body": "七天鑑賞期內可全額退款。"})
    assert create.status_code == 200
    assert create.json()["generation"] == 2
    assert "退貨政策" in create.json()["message"]

    docs = app_client.client.get(base).json()["documents"]
    assert len(docs) == 1
    external_ref = docs[0]["external_ref"]
    assert docs[0]["metadata"] == {"title": "退貨政策", "body": "七天鑑賞期內可全額退款。"}
    assert docs[0]["content"] == "退貨政策\n七天鑑賞期內可全額退款。"

    update = app_client.client.patch(f"{base}/{external_ref}", json={"title": "退貨政策", "body": "十四天鑑賞期內可全額退款。"})
    assert update.status_code == 200
    assert update.json()["generation"] == 3
    docs = app_client.client.get(base).json()["documents"]
    assert docs[0]["metadata"]["body"] == "十四天鑑賞期內可全額退款。"

    delete = app_client.client.delete(f"{base}/{external_ref}")
    assert delete.status_code == 200
    assert delete.json()["generation"] == 4
    docs = app_client.client.get(base).json()["documents"]
    assert docs == []


def test_editing_one_native_document_does_not_re_embed_others(app_client):
    """Reconfirms Phase 1's core content-addressable cache property, this
    time through the native write path: editing one document's content
    should only cost one new embedding call, not a re-embed of every
    other unchanged document in the collection."""
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    base = "/v1/admin/collections/rag-system/faq/documents"

    app_client.client.post(base, json={"title": "A", "body": "內容A"})
    r = app_client.client.post(base, json={"title": "B", "body": "內容B"})
    external_ref_b = next(d["external_ref"] for d in app_client.client.get(base).json()["documents"] if d["metadata"]["title"] == "B")

    calls_before = app_client.fake_embedding.call_count
    app_client.client.patch(f"{base}/{external_ref_b}", json={"title": "B", "body": "修改後的內容B"})
    assert app_client.fake_embedding.call_count == calls_before + 1


def test_native_document_routes_require_admin_role(app_client):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    base = "/v1/admin/collections/rag-system/faq/documents"

    # 這個native collection預設visibility_scope='company'，rag:user通過
    # can_view()（看得到），只是沒有edit_grant（can_edit()判斷失敗）——正確
    # 回應是403，不是401（401是「根本沒有rag:user/rag:admin角色」才會回的，
    # 見_require_view_access/_require_edit_access的分工）。
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"]))
    assert app_client.client.post(base, json={"title": "x", "body": "y"}).status_code == 403
    assert app_client.client.patch(f"{base}/whatever", json={"title": "x", "body": "y"}).status_code == 403
    assert app_client.client.delete(f"{base}/whatever").status_code == 403


def test_edit_keeps_previous_changes_while_embeddings_are_pending(app_client, monkeypatch):
    _as_admin(app_client)
    collection = "/v1/admin/collections/rag-system/faq"
    base = f"{collection}/documents"
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"}).is_success
    for title in ("A", "B"):
        assert app_client.client.post(base, json={"title": title, "body": f"{title} 原文"}).is_success
    refs = {doc["metadata"]["title"]: doc["external_ref"] for doc in app_client.client.get(base).json()["documents"]}

    monkeypatch.setattr(app_client.snapshot_service.config, "sync_max_misses", 0)
    calls_before = app_client.fake_embedding.call_count
    for title in ("A", "B"):
        response = app_client.client.patch(
            f"{base}/{refs[title]}", json={"title": title, "body": f"{title} 原文\n\n{title} 補充"}
        )
        assert response.is_success, response.text
        assert "索引建立中" in response.json()["message"]

    assert app_client.fake_embedding.call_count == calls_before
    assert app_client.client.get(f"{collection}/status").json()["active_generation"] == 3
    assert app_client.index_worker.process_one()  # 舊的待處理版本已被下一次存檔取代。
    assert app_client.fake_embedding.call_count == calls_before
    assert app_client.index_worker.process_one()
    assert app_client.client.get(f"{collection}/status").json()["active_generation"] == 5
    docs = app_client.client.get(base).json()["documents"]
    assert {doc["metadata"]["title"]: doc["metadata"]["body"] for doc in docs} == {
        "A": "A 原文\n\nA 補充",
        "B": "B 原文\n\nB 補充",
    }
    assert all(doc["has_embedding"] for doc in docs)
    assert app_client.fake_embedding.call_count == calls_before + 2


def test_native_document_missing_title_rejected(app_client):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    r = app_client.client.post("/v1/admin/collections/rag-system/faq/documents", json={"title": "  ", "body": "內容"})
    assert r.status_code == 400


def test_native_document_unknown_ref_is_404(app_client):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"})
    base = "/v1/admin/collections/rag-system/faq/documents"
    assert app_client.client.patch(f"{base}/not-a-real-ref", json={"title": "x", "body": "y"}).status_code == 404
    assert app_client.client.delete(f"{base}/not-a-real-ref").status_code == 404


def test_proxied_collection_unaffected_by_native_branching(app_client, monkeypatch):
    """Guards against the refactor of _resolve_origin_ref_or_error into
    _resolve_write_mode_or_error accidentally changing proxied behavior --
    a proxied collection's create must still go through write_proxy_client,
    not native_write_service."""
    import backend.write_proxy_client as write_proxy_client
    from helpers import build_snapshot_payload

    payload = build_snapshot_payload({"a": "內容甲"})
    payload["origin_ref"] = "示範"
    app_client.client.put(
        "/v1/collections/ws-a/snapshots/1", json=payload,
        headers={"X-System-Key": app_client.system_key_header("meeting-system")},
    )

    captured = {}

    def fake_create(system, origin_ref, payload):
        captured["called"] = True
        return True, 2, "✅ ok"

    monkeypatch.setattr(write_proxy_client, "create", fake_create)
    _as_admin(app_client)
    r = app_client.client.post(
        "/v1/admin/collections/meeting-system/ws-a/documents",
        json={"category": "glossary", "term": "x", "definition": "y", "confidence": "高", "status": "active", "reviewer_note": ""},
    )
    assert r.status_code == 200
    assert captured.get("called") is True
