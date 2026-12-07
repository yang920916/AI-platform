"""Phase 4: require_user_assertion's own auth-dependency behavior, driven
through the real /v1/me/collections route (matching this suite's existing
convention of testing dependencies via TestClient, not by calling them
directly) -- any failure talking to central-iam's /api/verify-user-assertion
is a flat 401 (connection error, non-200, no fallback local verification),
azp must match the calling system's own X-System-Key, and the caller must
hold at least one rag:* role."""

import backend.user_assertion_auth as user_assertion_auth


class _FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeHttpx:
    """Replaces user_assertion_auth's own `httpx` module reference (not the
    shared real httpx module) so other tests/modules are unaffected."""

    def __init__(self, response=None, raise_error=False):
        self._response = response
        self._raise_error = raise_error

    def post(self, *args, **kwargs):
        if self._raise_error:
            raise ConnectionError("central-iam unreachable")
        return self._response

    HTTPError = ConnectionError


def _me_request(app_client, system="meeting-system", bearer="fake-assertion"):
    headers = {"X-System-Key": app_client.system_key_header(system)}
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    return app_client.client.get("/v1/me/collections", headers=headers)


def test_missing_authorization_header_401(app_client):
    r = _me_request(app_client, bearer=None)
    assert r.status_code == 401


def test_central_iam_connection_error_is_401(app_client, monkeypatch):
    monkeypatch.setattr(user_assertion_auth, "httpx", _FakeHttpx(raise_error=True))
    assert _me_request(app_client).status_code == 401


def test_central_iam_non_200_is_401(app_client, monkeypatch):
    monkeypatch.setattr(user_assertion_auth, "httpx", _FakeHttpx(response=_FakeResponse(401)))
    assert _me_request(app_client).status_code == 401


def test_azp_mismatch_with_calling_system_is_401(app_client, monkeypatch):
    """assertion聲稱是核發給"other-system"的azp，但實際呼叫端的X-System-Key
    解析出"meeting-system"——不能讓這張assertion在別的呼叫系統身上生效。"""
    monkeypatch.setattr(user_assertion_auth, "httpx", _FakeHttpx(
        response=_FakeResponse(200, {"sub": "u1", "azp": "other-system", "department": None, "roles": ["rag:user"]})
    ))
    assert _me_request(app_client, system="meeting-system").status_code == 401


def test_user_without_any_rag_role_is_not_rejected(app_client, monkeypatch):
    """查詢資格不再取決於使用者有沒有 rag 角色（由呼叫系統與觀看權把關）。"""
    monkeypatch.setattr(user_assertion_auth, "httpx", _FakeHttpx(
        response=_FakeResponse(200, {"sub": "u1", "azp": "meeting-system", "department": None, "roles": ["meeting:user"]})
    ))
    r = _me_request(app_client)
    assert r.status_code == 200 and r.json() == {"collections": []}


def test_assertion_without_rag_role_resolves_to_empty_rag_roles(monkeypatch):
    """沒有 rag 角色 → roles 為空（不會有管理者旁路）；其他系統的角色一律忽略。"""
    monkeypatch.setattr(user_assertion_auth, "httpx", _FakeHttpx(
        response=_FakeResponse(200, {
            "sub": "u1", "azp": "meeting-system", "department": "業務部", "roles": ["meeting:admin", "iam:admin"],
        })
    ))
    user = user_assertion_auth.require_user_assertion(authorization="Bearer x", system="meeting-system")
    assert user["roles"] == [] and user["subject_id"] == "u1"


def test_valid_assertion_succeeds(app_client, monkeypatch):
    monkeypatch.setattr(user_assertion_auth, "httpx", _FakeHttpx(
        response=_FakeResponse(200, {"sub": "u1", "azp": "meeting-system", "department": "業務部", "roles": ["rag:user"]})
    ))
    r = _me_request(app_client)
    assert r.status_code == 200
    assert r.json() == {"collections": []}


# ---------------------------------------------------------------------------
# 沒有 rag 角色的人：看得到什麼、看不到什麼（整條路徑：資格 → 觀看權）
# ---------------------------------------------------------------------------


def _admin_session(app_client):
    import time

    import backend.session_auth as session_auth

    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "admin-sub", "username": "admin", "roles": ["rag:admin"], "exp": int(time.time()) + 3600}),
    )


def _grant_to_meeting(app_client, key):
    r = app_client.client.post(
        f"/v1/admin/collections/rag-system/{key}/clients", json={"client_system": "meeting-system"},
    )
    assert r.status_code == 200, r.text


def _as_assertion(monkeypatch, roles, department="業務部"):
    monkeypatch.setattr(user_assertion_auth, "httpx", _FakeHttpx(
        response=_FakeResponse(200, {
            "sub": "u1", "azp": "meeting-system", "department": department, "department_path": [department], "roles": roles,
        })
    ))


def test_employee_without_rag_role_sees_company_collections_only_through_an_entitled_system(app_client, monkeypatch):
    _admin_session(app_client)
    for key in ("public-faq", "rd-only", "not-entitled"):
        assert app_client.client.post("/v1/admin/collections", json={"collection_key": key}).status_code == 200
    app_client.client.put(
        "/v1/admin/collections/rag-system/rd-only/permissions",
        json={"visibility_scope": "restricted", "departments": ["研發部"]},
    )
    _grant_to_meeting(app_client, "public-faq")
    _grant_to_meeting(app_client, "rd-only")
    # not-entitled：呼叫系統沒有被授權查這個知識庫

    _as_assertion(monkeypatch, roles=["meeting:user"], department="業務部")
    listed = {c["collection_key"] for c in _me_request(app_client).json()["collections"]}
    assert listed == {"public-faq"}  # 全公司可見 ∧ 系統被授權；限定研發部的看不到；沒授權給系統的也看不到

    _as_assertion(monkeypatch, roles=["meeting:user"], department="研發部")
    listed = {c["collection_key"] for c in _me_request(app_client).json()["collections"]}
    assert listed == {"public-faq", "rd-only"}


def test_no_rag_role_never_gets_the_admin_bypass_but_rag_admin_still_does(app_client, monkeypatch):
    _admin_session(app_client)
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": "rd-only"}).status_code == 200
    app_client.client.put(
        "/v1/admin/collections/rag-system/rd-only/permissions",
        json={"visibility_scope": "restricted", "departments": ["研發部"]},
    )
    _grant_to_meeting(app_client, "rd-only")

    _as_assertion(monkeypatch, roles=["meeting:admin", "meeting:user"], department="業務部")
    assert _me_request(app_client).json()["collections"] == []

    _as_assertion(monkeypatch, roles=["rag:admin"], department="業務部")
    assert {c["collection_key"] for c in _me_request(app_client).json()["collections"]} == {"rd-only"}


def test_multi_query_works_for_an_employee_without_a_rag_role(app_client, monkeypatch):
    _admin_session(app_client)
    assert app_client.client.post("/v1/admin/collections", json={"collection_key": "faq"}).status_code == 200
    assert app_client.client.post(
        "/v1/admin/collections/rag-system/faq/documents", json={"title": "退貨政策", "body": "七天內可退貨。"},
    ).status_code == 200
    _grant_to_meeting(app_client, "faq")

    _as_assertion(monkeypatch, roles=["meeting:user"])
    r = app_client.client.post(
        "/v1/me/query", json={"query_text": "退貨政策\n七天內可退貨。"},
        headers={"X-System-Key": app_client.system_key_header("meeting-system"), "Authorization": "Bearer fake"},
    )
    assert r.status_code == 200 and r.json()["state"] == "ok"
    assert r.json()["matches"][0]["title"] == "退貨政策"


def test_admin_console_still_requires_a_rag_role(app_client):
    """查詢路徑不要求 rag 角色，但管理頁與 /v1/admin/* 一樣只認 rag:user／rag:admin。"""
    import time

    import backend.session_auth as session_auth

    app_client.client.cookies.set(
        session_auth.SESSION_COOKIE_NAME,
        session_auth.sign_data({"subject_id": "u1", "username": "u1", "roles": ["meeting:user"], "exp": int(time.time()) + 3600}),
    )
    assert app_client.client.get("/v1/admin/collections").status_code == 401
    assert app_client.client.get("/v1/admin/folders").status_code == 401
