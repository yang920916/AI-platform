"""RAG知識庫部門權限管理企劃書 V0.4：證明「GET /v1/admin/collections清單過濾
掉看不到的collection」不是只有列表層級的裝飾——一個rag:user對一個他看不到
的collection直接打documents/status，一樣要被擋下來（404，跟collection真的
不存在時一樣），不能因為繞過列表、直接打URL就看得到內容。"""

import time

import backend.session_auth as session_auth


def _cookie(roles, username="user1", subject_id="user1-sub", department=None):
    return session_auth.sign_data({
        "subject_id": subject_id, "username": username, "department": department,
        "roles": roles, "exp": int(time.time()) + 3600,
    })


def _as_admin(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"], username="admin1", subject_id="admin1-sub"))


def _make_restricted_collection(app_client, collection_key, departments):
    _as_admin(app_client)
    app_client.client.post("/v1/admin/collections", json={"collection_key": collection_key})
    app_client.client.put(
        f"/v1/admin/collections/rag-system/{collection_key}/permissions",
        json={"visibility_scope": "restricted", "departments": departments},
    )


def test_collection_hidden_from_list_is_also_hidden_from_direct_document_url(app_client):
    _make_restricted_collection(app_client, "faq-hidden", ["業務部"])

    # 部門不符的rag:user：確認清單真的看不到。
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department="行銷課"))
    listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert not any(c["collection_key"] == "faq-hidden" for c in listing)

    # 繞過清單，直接打URL：一樣要被擋下來，不能看到文件內容或世代狀態。
    assert app_client.client.get("/v1/admin/collections/rag-system/faq-hidden/documents").status_code == 404
    assert app_client.client.get("/v1/admin/collections/rag-system/faq-hidden/status").status_code == 404
    assert app_client.client.post("/v1/admin/collections/rag-system/faq-hidden/documents", json={"title": "x", "body": "y"}).status_code == 404


def test_collection_visible_to_matching_department_but_still_not_editable(app_client):
    _make_restricted_collection(app_client, "faq-visible", ["業務部"])

    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department="業務部"))
    listing = app_client.client.get("/v1/admin/collections").json()["collections"]
    assert any(c["collection_key"] == "faq-visible" for c in listing)
    assert app_client.client.get("/v1/admin/collections/rag-system/faq-visible/documents").status_code == 200
    # 看得到不等於能編輯——沒有edit_grant一樣是403，不是404（已經證明collection存在、只是沒權限改)。
    assert app_client.client.post("/v1/admin/collections/rag-system/faq-visible/documents", json={"title": "x", "body": "y"}).status_code == 403


def test_nonexistent_collection_and_hidden_collection_return_identical_404(app_client):
    """清單過濾不能變成「可以用狀態碼猜出哪些collection_key存在」的側信道——
    真的不存在、跟存在但你看不到，回應要一模一樣。"""
    _make_restricted_collection(app_client, "faq-secret", ["業務部"])
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department="行銷課"))

    hidden_resp = app_client.client.get("/v1/admin/collections/rag-system/faq-secret/documents")
    missing_resp = app_client.client.get("/v1/admin/collections/rag-system/definitely-does-not-exist/documents")
    assert hidden_resp.status_code == missing_resp.status_code == 404
