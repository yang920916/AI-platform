"""EduTrack v3.6 的 HTTP 路由層驗證（匯入批次、寄件人、取件介面、重寄補寄件人）。

以 FastAPI TestClient 直接掛 routes_hr／routes_v2，覆寫登入相依（不經 SSO）。
同樣請對拋棄式資料庫執行。需要的環境變數：
    EDUTRACK_MAIL_ENABLED=true  MAIL_WORKER_TOKEN=test-worker-token
    DB_HOST／DB_PORT／DB_NAME／DB_USER／DB_PASSWORD

    cd edutrack-system && python -m tests.test_routes_import_undo_sender
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import routes_hr, routes_v2
from backend.database import edutrack_db
from backend.session_auth import get_current_user, require_hr
from tests.test_import_undo_sender import check, cleanup, emp

TOKEN = "test-worker-token"


def main():
    cleanup()
    app = FastAPI()
    app.include_router(routes_hr.router)
    app.include_router(routes_v2.router)
    user = {"employeeId": "T-HR1", "role": "hr"}
    app.dependency_overrides[require_hr] = lambda: user
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)
    try:
        emp("T-HR1", "王需要", role="hr", email="hr1@example.com", nickname="阿需")
        emp("T-E2", "同仁二", email="e2@example.com")
        emp("T-E3", "同仁三", historyBaseHours=40, historyBaseYear=2026)

        # ---- 匯入 + 批次登記 + 清單 + 復原（HTTP）
        batch = "B-T5-0005-eeee"
        rows = [{"employeeId": "T-E2", "category": "internal", "hours": 3, "minutes": 0, "trainingDate": "2026-03-10", "title": "課A"},
                {"employeeId": "T-E3", "category": "external", "hours": 6, "minutes": 0, "trainingDate": "2026-03-11", "title": "課B"}]
        meta = {"fileName": "歷史.xlsx", "mode": "一般明細", "baseResets": [{"employeeId": "T-E3", "hours": 40, "year": 2026}]}
        r = client.post("/api/records/import", json={"rows": rows, "batchId": batch, "meta": meta})
        check(r.status_code == 200 and r.json()["count"] == 2, "POST /api/records/import 帶 meta 成功")
        client.post("/api/employees", json={"employeeId": "T-E3", "historyBaseHours": 0})
        r = client.get("/api/import-batches")
        b = next(x for x in r.json() if x["batchId"] == batch)
        check((b["count"], b["fileName"], b["operatorName"], b["baseResetCount"]) == (2, "歷史.xlsx", "王需要", 1), "GET /api/import-batches 顯示批次與來源檔名")
        r = client.post(f"/api/import-batches/{batch}/undo")
        check(r.status_code == 200 and r.json()["removed"] == 2 and r.json()["restoredBases"] == 1, "POST undo 成功並還原歷史基數")
        check(client.post(f"/api/import-batches/{batch}/undo").status_code == 400, "重複復原回 400")
        check(client.post("/api/import-batches/B-T9-9999-zzzz/undo").status_code == 404, "查無批次回 404")
        check(client.post("/api/import-batches/oops/undo").status_code == 400, "批次編號不正確回 400")

        # ---- 寄信：排入（寄件人＝操作者）→ 取件回傳 fromEmail → 回報
        item = {"employeeId": "T-E2", "kind": "personal", "subject": "【教育訓練】", "html": "<p>x</p>", "text": "x"}
        r = client.post("/api/mail/enqueue", json={"mails": [item], "filterDesc": "測試"})
        check(r.status_code == 200 and r.json()["queued"] == 1, "POST /api/mail/enqueue 成功")
        r = client.post("/api/mail/worker/claim", json={"token": TOKEN, "limit": 10})
        mails = [m for m in r.json()["mails"] if m["toEmail"] == "e2@example.com"]
        check(len(mails) == 1 and mails[0]["fromEmail"] == "hr1@example.com" and mails[0]["fromName"] == "王需要",
              "取件介面回傳寄件人 fromEmail／fromName")
        res = client.post("/api/mail/worker/report", json={"token": TOKEN, "results": [
            {"mailId": mails[0]["mailId"], "claimId": mails[0]["claimId"], "ok": False, "error": "550 no relay"}]})
        check(res.json()["failed"] == 1, "回報失敗")

        # ---- 舊信（沒有寄件人）→ 重寄時以按重寄的人補上；他沒有 Email 則拒絕
        with edutrack_db.connect() as c:
            c.execute("UPDATE mail_queue SET from_email='', from_name='' WHERE mail_id=?", (mails[0]["mailId"],))
            batch_id = c.execute("SELECT batch_id FROM mail_queue WHERE mail_id=?", (mails[0]["mailId"],)).fetchone()["batch_id"]
            c.execute("UPDATE employees SET email='' WHERE employee_id='T-HR1'")
        r = client.post(f"/api/mail/requeue/{batch_id}")
        check(r.status_code == 400 and "沒有寄件人" in r.json()["detail"], "重寄舊信但操作者沒有 Email → 400")
        with edutrack_db.connect() as c:
            c.execute("UPDATE employees SET email='hr1@example.com' WHERE employee_id='T-HR1'")
        r = client.post(f"/api/mail/requeue/{batch_id}")
        check(r.status_code == 200 and r.json()["requeued"] == 1, "補上 Email 後重寄成功")
        with edutrack_db.connect() as c:
            row = c.execute("SELECT from_email, status FROM mail_queue WHERE mail_id=?", (mails[0]["mailId"],)).fetchone()
        check((row["from_email"], row["status"]) == ("hr1@example.com", "queued"), "舊信已補上寄件人並回到待寄")

        # ---- 操作者沒有 Email → enqueue 400
        with edutrack_db.connect() as c:
            c.execute("UPDATE employees SET email='' WHERE employee_id='T-HR1'")
        r = client.post("/api/mail/enqueue", json={"mails": [item]})
        check(r.status_code == 400 and "沒有 Email" in r.json()["detail"], "操作者沒有 Email → POST /api/mail/enqueue 回 400")
        print("ALL PASSED")
    finally:
        cleanup()
        edutrack_db.close()


if __name__ == "__main__":
    main()
