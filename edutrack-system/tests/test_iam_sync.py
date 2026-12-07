"""EduTrack 從中央 IAM 補 Email／本名：補空白、不覆蓋、回報差異。

對**拋棄式** PostgreSQL 執行（會建立並清掉 T-* 測試資料）。中央 IAM 以假資料取代，
不需要真的連線：
    cd edutrack-system && python -m tests.test_iam_sync
"""

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import iam_sync, routes_hr
from backend.database import edutrack_db
from backend.session_auth import require_hr
from tests.test_import_undo_sender import check, cleanup, emp


def iam_user(username, legal, display, email, active=True):
    return {"preferred_username": username, "legal_name": legal, "name": display, "email": email, "active": active,
            "roles": ["edutrack:user"]}


def main():
    cleanup()
    try:
        # ---- plan_identity（純函式）
        base = {"employee_id": "H1", "name": "王小明", "nickname": "", "email": ""}
        u, f = iam_sync.plan_identity(base, "王小明", "小明", "a@x.com")
        check(u == {"email": "a@x.com", "nickname": "小明"} and f["emailFilled"] and not f["nameFixed"],
              "姓名已是本名：只補信箱與綽號")
        u, f = iam_sync.plan_identity({**base, "name": "王曉明（HR 自填）"}, "王小明", "小明", "a@x.com")
        check("name" not in u, "HR 已填、且與 IAM 顯示名稱不同的姓名不動")
        u, f = iam_sync.plan_identity({**base, "email": "me@x.com"}, "王小明", "王小明", "other@x.com")
        check("email" not in u and f["emailConflict"], "兩邊信箱不同：不覆蓋，回報差異")
        u, f = iam_sync.plan_identity({**base, "email": "bad"}, "王小明", "王小明", "a@x.com")
        check(u.get("email") == "a@x.com", "本地信箱格式不正確：用 IAM 的補上")
        u, f = iam_sync.plan_identity(base, "王小明", "王小明", "")
        check(u == {}, "IAM 沒有信箱、本名也沒有變化：什麼都不改")

        # ---- 全公司同步
        emp("T-A", "阿需", email="")                       # 名冊姓名是顯示名稱（綽號）
        edutrack_db.get_or_create_employee("T-B", "", "employee")   # 匯入／SSO 沒帶名稱：name＝工號
        emp("T-C", "王三", email="c@local.com")            # 已有信箱，與 IAM 不同
        emp("T-D", "同仁D", email="")                      # IAM 沒有這個人
        emp("T-E", "同仁E", email="", status="停用")        # 停用：不算缺信箱
        emp("T-F", "同仁F", email="bad")
        iam = [
            iam_user("t-a", "王需要", "阿需", "A@Corp.example"),
            iam_user("T-B", "陳二", "小二", "b@corp.example"),
            iam_user("T-C", "王三", "三三", "c@iam.com"),
            iam_user("T-F", "同仁F", "同仁F", "f@corp.example"),
            iam_user("T-G", "不在 EduTrack", "G", "g@corp.example"),
            iam_user("T-D", "同仁D", "同仁D", "d@corp.example", active=False),   # IAM 已停用：不採用
        ]
        iam_sync.fetch_iam_users = lambda: iam
        r = iam_sync.sync_from_iam()
        check((r["emailFilled"], r["emailConflicts"], r["namesFixed"], r["nicknamesFilled"]) == (3, 1, 2, 3),
              f"補 3 位信箱、1 位差異、改 2 位本名、補 3 位綽號（實際 {r}）")
        a, b, c = (edutrack_db.get_employee(i) for i in ("T-A", "T-B", "T-C"))
        check((a["name"], a["nickname"], a["email"]) == ("王需要", "阿需", "a@corp.example"), "阿需 → 本名王需要、綽號阿需、信箱補上（小寫）")
        check((b["name"], b["nickname"], b["email"]) == ("陳二", "小二", "b@corp.example"), "姓名是工號 → 換成本名")
        check((c["name"], c["email"], c["nickname"]) == ("王三", "c@local.com", "三三"), "已有的本地信箱不覆蓋")
        check(edutrack_db.get_employee("T-F")["email"] == "f@corp.example", "格式不正確的信箱被 IAM 的有效信箱取代")
        check(r["conflictSamples"] == [{"employeeId": "T-C", "name": "王三", "local": "c@local.com", "iam": "c@iam.com"}],
              "回報差異清單")
        check(r["emailStillMissing"] == 1 and r["missingSamples"][0]["employeeId"] == "T-D" and not r["missingSamples"][0]["inIam"],
              "只剩 T-D 沒有信箱（停用的 T-E 不算）")
        check(r["notInIam"] >= 2, "不在中央 IAM 的員工有被回報")
        check(edutrack_db.get_employee("T-G") is None, "同步不會新增員工")
        check(edutrack_db.get_employee("T-D")["email"] == "", "IAM 已停用的帳號不採用")

        r2 = iam_sync.sync_from_iam()
        check((r2["emailFilled"], r2["namesFixed"], r2["nicknamesFilled"]) == (0, 0, 0), "重複同步不會再改任何資料")

        # ---- 登入時補自己
        flags = iam_sync.apply_login_identity("T-D", "同仁D", "同仁D", "D@Corp.example")
        check(flags["emailFilled"] and edutrack_db.get_employee("T-D")["email"] == "d@corp.example", "SSO 登入時用 /userinfo 補自己的信箱")
        check(iam_sync.apply_login_identity("T-NOPE", "x", "x", "x@x.com") == {}, "名冊沒有這個人：略過")

        # ---- 背景同步節流
        iam_sync._last_run = 0.0
        check(iam_sync.sync_throttled() is not None, "背景同步：第一次會執行")
        check(iam_sync.sync_throttled() is None, "背景同步：10 分鐘內不重複執行")
        iam_sync._last_run = 0.0
        def boom():
            raise iam_sync.IamSyncError("連不上")
        iam_sync.fetch_iam_users = boom
        check(iam_sync.sync_throttled() is None, "背景同步：IAM 連不上只記 log、不丟例外")

        # ---- fetch_iam_users（HTTP 層）
        real_fetch = iam_sync.__dict__["fetch_iam_users"]
        import importlib
        importlib.reload(iam_sync)

        class Resp:
            def __init__(self, code, body=None):
                self.status_code, self._body = code, body
            def json(self):
                if self._body is None:
                    raise ValueError("no json")
                return self._body

        for code, body, expect in [(401, None, "拒絕"), (500, None, "HTTP 500"), (200, {"users": "oops"}, "格式"), (200, None, "格式")]:
            iam_sync.httpx.post = lambda *a, _c=code, _b=body, **k: Resp(_c, _b)
            try:
                iam_sync.fetch_iam_users()
            except iam_sync.IamSyncError as exc:
                check(expect in str(exc), f"HTTP {code} → IamSyncError「{expect}」")
            else:
                raise AssertionError("應丟出 IamSyncError")
        def net_down(*a, **k):
            raise httpx.ConnectError("down")
        iam_sync.httpx.post = net_down
        try:
            iam_sync.fetch_iam_users()
        except iam_sync.IamSyncError as exc:
            check("無法連到" in str(exc), "連不上 → IamSyncError")
        iam_sync.httpx.post = lambda *a, **k: Resp(200, {"users": [{"preferred_username": "x"}]})
        check(iam_sync.fetch_iam_users() == [{"preferred_username": "x"}], "200 → 回傳 users")

        # ---- HTTP 路由
        import backend.routes_hr as hr_module
        app = FastAPI()
        app.include_router(hr_module.router)
        app.dependency_overrides[require_hr] = lambda: {"employeeId": "T-A", "role": "hr"}
        client = TestClient(app)
        hr_module.iam_sync.fetch_iam_users = lambda: [iam_user("T-D", "同仁D", "同仁D", "d@corp.example")]
        res = client.post("/api/employees/sync-iam")
        check(res.status_code == 200 and "emailFilled" in res.json(), "POST /api/employees/sync-iam 成功")
        def down():
            raise hr_module.iam_sync.IamSyncError("無法連到中央 IAM，請稍後再試")
        hr_module.iam_sync.fetch_iam_users = down
        res = client.post("/api/employees/sync-iam")
        check(res.status_code == 502 and "中央 IAM" in res.json()["detail"], "IAM 連不上 → 502 與可讀訊息")
        # ---- HR 載入名冊就在背景補一次（HTTP）
        calls = []
        hr_module.iam_sync.sync_throttled = lambda: calls.append(1)
        res = client.get("/api/employees")
        check(res.status_code == 200 and isinstance(res.json(), list), "GET /api/employees 照常回傳名冊")
        check(calls == [1], "GET /api/employees：HR 載入名冊時在背景觸發一次 IAM 同步")
        check(any(row["employeeId"] == "T-A" for row in res.json()), "名冊內容不受背景同步影響")
        print("ALL PASSED")
    finally:
        cleanup()
        edutrack_db.close()


if __name__ == "__main__":
    main()
