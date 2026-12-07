"""Role-gating tests for the /v1/admin/* browse API and the /admin page
itself (Phase 2b Slice 1). By the time a request reaches these routes the
OAuth dance is already finished -- only the signed session cookie matters --
so these tests build a valid cookie directly with session_auth.sign_data()
rather than exercising a real central-iam."""

import time

import backend.session_auth as session_auth


def _cookie(roles, exp_delta=3600):
    return session_auth.sign_data({"username": "tester", "roles": roles, "exp": int(time.time()) + exp_delta})


def test_admin_collections_requires_session(app_client):
    r = app_client.client.get("/v1/admin/collections")
    assert r.status_code == 401


def test_admin_collections_rejects_role_without_rag_access(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["meeting:user"]))
    r = app_client.client.get("/v1/admin/collections")
    assert r.status_code == 401


def test_admin_collections_accepts_rag_user_role(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"]))
    r = app_client.client.get("/v1/admin/collections")
    assert r.status_code == 200
    import backend.config as config_module

    # embedding：目前部署設定的向量模型，頁面用它判斷哪些知識庫的向量是舊模型算的（見 test_admin_vector_state.py）
    assert r.json() == {
        "is_admin": False,
        "embedding": {"model": config_module.config.embedding_model, "revision": config_module.config.embedding_revision},
        "collections": [],
    }


def test_admin_collections_accepts_rag_admin_role(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:admin"]))
    r = app_client.client.get("/v1/admin/collections")
    assert r.status_code == 200


def test_admin_page_redirects_to_login_without_session(app_client):
    r = app_client.client.get("/admin", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_admin_page_served_with_valid_session(app_client):
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"]))
    r = app_client.client.get("/admin", follow_redirects=False)
    assert r.status_code == 200
    assert "RAG 知識檢索子系統" in r.text
