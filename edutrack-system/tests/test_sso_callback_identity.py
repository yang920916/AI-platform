"""SSO 登入回呼（/auth/callback）：用 IAM 的 legal_name／email 建檔與補空白，HR 登入觸發背景同步。

以假的 central-iam（/oauth/token、/userinfo）取代真實連線，對**拋棄式** PostgreSQL 執行：
    cd edutrack-system && python -m tests.test_sso_callback_identity
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import auth_routes, iam_sync
from backend.database import edutrack_db
from backend.session_auth import OAUTH_STATE_COOKIE_NAME, sign_data
from tests.test_import_undo_sender import check, cleanup, emp


class FakeResponse:
    def __init__(self, code, body):
        self.status_code, self._body = code, body

    def json(self):
        return self._body


def fake_client(profile):
    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            return FakeResponse(200, {"access_token": "tok"})

        async def get(self, url, **kw):
            return FakeResponse(200, profile)
    return FakeClient


def login(client, profile):
    auth_routes.httpx.AsyncClient = fake_client(profile)
    state = sign_data({"state": "S", "verifier": "V", "exp": 4102444800})
    # 直接在這次請求帶 cookie（不經 TestClient 的 cookie jar，避免網域比對問題）
    return client.get("/auth/callback", params={"code": "c", "state": "S"},
                      headers={"Cookie": f"{OAUTH_STATE_COOKIE_NAME}={state}"}, follow_redirects=False)


def main():
    cleanup()
    app = FastAPI()
    app.include_router(auth_routes.router)
    client = TestClient(app)
    calls = []
    original = iam_sync.sync_throttled
    iam_sync.sync_throttled = lambda: calls.append(1)
    try:
        # 新員工第一次登入：name＝本名、顯示名稱＝綽號、信箱由 IAM 帶入
        r = login(client, {"preferred_username": "t-sso1", "name": "阿需", "legal_name": "王需要",
                           "email": "SSO1@Corp.example", "roles": ["edutrack:user"]})
        e = edutrack_db.get_employee("T-SSO1")
        check(r.status_code == 303 and (e["name"], e["nickname"], e["email"], e["role"]) == ("王需要", "阿需", "sso1@corp.example", "employee"),
              "首次登入：本名、綽號、信箱都由 IAM 帶入")
        check(calls == [], "一般員工登入不觸發全公司同步")

        # 已存在、信箱空白、姓名是占位值：只補空白
        emp("T-SSO2", "阿二", email="")
        login(client, {"preferred_username": "T-SSO2", "name": "阿二", "legal_name": "陳二", "email": "sso2@corp.example",
                       "roles": ["edutrack:user"]})
        e = edutrack_db.get_employee("T-SSO2")
        check((e["name"], e["nickname"], e["email"]) == ("陳二", "阿二", "sso2@corp.example"), "既有員工登入：補信箱、占位姓名換本名、綽號補上")

        # HR 已填的資料不被覆蓋；HR 登入會觸發背景同步
        emp("T-SSO3", "HR 自填姓名", email="mine@local.com", role="hr")
        r = login(client, {"preferred_username": "T-SSO3", "name": "暱稱", "legal_name": "別的名字", "email": "other@iam.com",
                           "roles": ["edutrack:admin"]})
        e = edutrack_db.get_employee("T-SSO3")
        check((e["name"], e["email"]) == ("HR 自填姓名", "mine@local.com"), "HR 已填的姓名與信箱不被覆蓋")
        check(calls == [1], "HR 登入：背景觸發全公司同步")
        print("ALL PASSED")
    finally:
        iam_sync.sync_throttled = original
        cleanup()
        edutrack_db.close()


if __name__ == "__main__":
    main()
