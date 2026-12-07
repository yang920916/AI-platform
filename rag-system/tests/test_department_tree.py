"""組織樹（central-iam 的 department_path）對 rag-system 授權的影響：授權給
上層部門，底下各層部門的成員也符合；舊版 IAM／舊 session 沒有部門鏈時退回
只比對自己那一層（行為與組織樹上線前完全相同）。"""

import time

import backend.iam_directory_client as iam_directory_client
import backend.permissions as permissions
import backend.session_auth as session_auth
import backend.user_assertion_auth as user_assertion_auth


def _cookie(roles, department=None, department_path=None, subject_id="user1-sub"):
    payload = {
        "subject_id": subject_id, "username": "user1", "department": department,
        "roles": roles, "exp": int(time.time()) + 3600,
    }
    if department_path is not None:
        payload["department_path"] = department_path
    return session_auth.sign_data(payload)


def _restricted_collection(app_client, key, departments):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin-sub", "username": "admin", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": key}).status_code == 200
    r = app_client.client.put(
        f"/v1/admin/collections/rag-system/{key}/permissions",
        json={"visibility_scope": "restricted", "departments": departments},
    )
    assert r.status_code == 200


def _visible_keys(app_client):
    return {c["collection_key"] for c in app_client.client.get("/v1/admin/collections").json()["collections"]}


def test_department_chain_helper_prefers_path_and_falls_back_to_own_department():
    assert permissions.department_chain({"department": "化學課", "department_path": ["研發部", "化學課"]}) == ["研發部", "化學課"]
    assert permissions.department_chain({"department": "化學課"}) == ["化學課"]
    assert permissions.department_chain({"department": "化學課", "department_path": []}) == ["化學課"]
    assert permissions.department_chain({}) == []


def test_grant_to_parent_department_covers_members_of_child_departments(app_client):
    _restricted_collection(app_client, "rd-docs", ["研發部"])

    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        _cookie(["rag:user"], department="化學課", department_path=["研發部", "化學課"]),
    )
    assert "rd-docs" in _visible_keys(app_client)
    assert app_client.client.get("/v1/admin/collections/rag-system/rd-docs/documents").status_code == 200

    # 不在研發部底下的使用者仍然看不到
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        _cookie(["rag:user"], department="生產課", department_path=["生產課"]),
    )
    assert "rd-docs" not in _visible_keys(app_client)
    assert app_client.client.get("/v1/admin/collections/rag-system/rd-docs/documents").status_code == 404


def test_session_without_department_path_falls_back_to_exact_department_match(app_client):
    _restricted_collection(app_client, "rd-docs", ["研發部"])

    # 舊 session cookie（沒有 department_path）：部門就是「研發部」本身 → 命中
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department="研發部"))
    assert "rd-docs" in _visible_keys(app_client)

    # 舊 session、部門是底下的課 → 沒有鏈就只能比對自己，不命中（與上線前相同）
    app_client.client.cookies.set(session_auth.SESSION_COOKIE_NAME, _cookie(["rag:user"], department="化學課"))
    assert "rd-docs" not in _visible_keys(app_client)


def test_grant_to_a_child_department_does_not_cover_the_parent(app_client):
    """授權往下涵蓋，不往上：只開放給化學課，研發部層級的人（沒有掛在化學課
    底下）看不到。主管往下看是另外的需求，這一版沒有。"""
    _restricted_collection(app_client, "chem-only", ["化學課"])
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        _cookie(["rag:user"], department="研發部", department_path=["研發部"]),
    )
    assert "chem-only" not in _visible_keys(app_client)


def test_me_endpoint_uses_department_path_from_the_assertion(app_client, monkeypatch):
    _restricted_collection(app_client, "rd-docs", ["研發部"])
    app_client.client.post("/v1/admin/collections/rag-system/rd-docs/clients", json={"client_system": "meeting-system"})

    class _Response:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class _Httpx:
        HTTPError = ConnectionError

        def __init__(self, payload):
            self._payload = payload

        def post(self, *args, **kwargs):
            return _Response(self._payload)

    def list_for(claims):
        monkeypatch.setattr(user_assertion_auth, "httpx", _Httpx(claims))
        r = app_client.client.get(
            "/v1/me/collections",
            headers={"X-System-Key": app_client.system_key_header("meeting-system"), "Authorization": "Bearer fake"},
        )
        assert r.status_code == 200, r.text
        return {c["collection_key"] for c in r.json()["collections"]}

    base = {"sub": "u1", "azp": "meeting-system", "roles": ["rag:user"], "department": "化學課"}
    assert "rd-docs" in list_for({**base, "department_path": ["研發部", "化學課"]})
    # 舊版 central-iam 的驗證回應沒有 department_path → 只比對自己 → 不命中
    assert "rd-docs" not in list_for(base)


def test_directory_returns_tree_when_central_iam_provides_it(app_client, monkeypatch):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin-sub", "username": "admin", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )
    monkeypatch.setattr(iam_directory_client, "list_client_users", lambda: [
        {"sub": "a", "preferred_username": "alice", "name": "Alice", "department": "化學課"},
    ])
    monkeypatch.setattr(iam_directory_client, "list_departments", lambda: [
        {"name": "研發部", "depth": 0, "path": ["研發部"], "user_count": 0},
        {"name": "化學課", "depth": 1, "path": ["研發部", "化學課"], "user_count": 1},
    ])
    result = app_client.client.get("/v1/admin/directory/users").json()
    assert result["departments"] == ["研發部", "化學課"]  # 沒有任何成員的上層部門也在清單內
    assert result["department_tree"][1] == {"name": "化學課", "depth": 1, "path": ["研發部", "化學課"]}


def test_directory_falls_back_to_user_derived_departments_for_old_central_iam(app_client, monkeypatch):
    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin-sub", "username": "admin", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )
    monkeypatch.setattr(iam_directory_client, "list_client_users", lambda: [
        {"sub": "a", "preferred_username": "alice", "name": "Alice", "department": "業務部"},
    ])

    def _unavailable():
        raise iam_directory_client.IamDirectoryError("HTTP 404")

    monkeypatch.setattr(iam_directory_client, "list_departments", _unavailable)
    result = app_client.client.get("/v1/admin/directory/users").json()
    assert result["departments"] == ["業務部"]
    assert result["department_tree"] == [{"name": "業務部", "depth": 0, "path": ["業務部"]}]
