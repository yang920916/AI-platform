"""EduTrack 直接寄送：確認寄送後由後端自己連 SMTP 寄出（以假的 SMTP 取代，不會真的寄信）。

對**拋棄式** PostgreSQL 執行（會建立並清掉 T-* 測試資料）：
    cd edutrack-system && python -m tests.test_direct_mail
"""

import smtplib
from email import message_from_bytes, policy

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import mail_sender, routes_v2
from backend.config import config
from backend.database import edutrack_db
from backend.session_auth import get_current_user, require_hr
from tests.test_import_undo_sender import check, cleanup, emp

SENT: list[dict] = []
BEHAVIOR = {"connect_error": None, "recipient_refused": set(), "disconnect_on": None}


class FakeSMTP:
    def __init__(self, host, port, timeout=None):
        if BEHAVIOR["connect_error"]:
            raise BEHAVIOR["connect_error"]
        self.host, self.port = host, port

    def ehlo(self): return (250, b"ok")
    def starttls(self, context=None): pass
    def login(self, u, p): pass
    def quit(self): pass

    def send_message(self, msg, from_addr=None, to_addrs=None):
        to = to_addrs[0]
        if to in BEHAVIOR["recipient_refused"]:
            raise smtplib.SMTPRecipientsRefused({to: (550, b"mailbox unavailable")})
        if BEHAVIOR["disconnect_on"] == to:
            BEHAVIOR["disconnect_on"] = None
            raise smtplib.SMTPServerDisconnected("closed")
        parsed = message_from_bytes(msg.as_bytes(), policy=policy.default)
        SENT.append({"from": str(parsed["From"]), "reply_to": str(parsed["Reply-To"] or ""), "to": to,
                     "envelope_from": from_addr, "subject": str(parsed["Subject"]),
                     "has_html": parsed.get_body(preferencelist=("html",)) is not None})


def status_of(mail_id_to):
    with edutrack_db.connect() as c:
        rows = c.execute("SELECT to_email, status, error_message, html_body, attempts FROM mail_queue WHERE employee_id LIKE ? ORDER BY to_email",
                         ("T-%",)).fetchall()
    return {r["to_email"]: r for r in rows}


def main():
    cleanup()
    real_smtp = smtplib.SMTP
    smtplib.SMTP = FakeSMTP
    saved = {k: getattr(config, k) for k in ("mail_enabled", "mail_delivery", "smtp_host", "mail_sender_mode", "mail_fixed_from", "mail_fixed_from_name", "mail_worker_token")}
    try:
        config.mail_enabled, config.mail_delivery, config.smtp_host = True, "direct", "192.0.2.12"
        config.mail_sender_mode, config.mail_fixed_from, config.mail_fixed_from_name = "fixed", "ai@corp.example", "教育訓練時數管理系統"

        emp("T-HR1", "許尚文", role="hr", email="hr1@corp.example")
        for i in (1, 2, 3):
            emp(f"T-E{i}", f"同仁{i}", email=f"e{i}@corp.example")
        hr = edutrack_db.get_employee("T-HR1")
        item = lambda i: {"employeeId": f"T-E{i}", "kind": "personal", "subject": f"【教育訓練】同仁{i}", "html": "<p>x</p>", "text": "x"}

        # ---- 設定檢查
        check(mail_sender.direct_enabled() and mail_sender.config_problem() == "", "設定完整：直接寄送可用")
        config.mail_fixed_from = ""
        check("EDUTRACK_MAIL_FIXED_FROM" in mail_sender.config_problem(), "fixed 模式沒有固定寄件地址 → 回報設定不完整")
        config.mail_fixed_from = "ai@corp.example"

        # ---- 固定寄件人：整批寄出
        mail_sender_result = None
        from backend import advanced_db
        r = advanced_db.mail_enqueue({"mails": [item(1), item(2), item(3)], "filterDesc": "測試"}, hr)
        check(r["queued"] == 3, "排入 3 封")
        out = mail_sender.drain()
        check(out == {"sent": 3, "failed": 0}, f"直接寄出 3 封（{out}）")
        check(len(SENT) == 3 and all(s["from"] == "教育訓練時數管理系統 <ai@corp.example>" for s in SENT),
              "固定模式：寄件人是「教育訓練時數管理系統 <固定寄件地址>」（不帶 HR 姓名）")
        check(all(s["reply_to"] == "" and s["envelope_from"] == "ai@corp.example" for s in SENT),
              "固定模式不設 Reply-To，SMTP 信封寄件人＝固定寄件地址")
        check(all(s["has_html"] for s in SENT), "同時帶 HTML 與純文字版")
        st = status_of(None)
        check(all(v["status"] == "sent" and v["html_body"] == "" for v in st.values()), "狀態為已寄，內文已清空")

        # ---- 固定模式不要求 HR 本人有 Email（寄件地址是系統信箱）
        emp("T-HR2", "人資乙", role="hr", email="")
        hr2 = edutrack_db.get_employee("T-HR2")
        r = advanced_db.mail_enqueue({"mails": [item(2)], "filterDesc": "無信箱的 HR"}, hr2)
        check(r["queued"] == 1, "固定模式：HR 本人沒有 Email 也能排入")
        with edutrack_db.connect() as c:
            check(c.execute("SELECT from_email FROM mail_queue WHERE batch_id=?", (r["batchId"],)).fetchone()["from_email"] == "",
                  "操作者沒有 Email 時 from_email 記為空")
        SENT.clear()
        mail_sender.drain()
        check(len(SENT) == 1 and SENT[0]["from"] == "教育訓練時數管理系統 <ai@corp.example>", "照樣以系統信箱寄出")
        # operator 模式則維持「HR 本人沒有 Email 就拒絕」
        config.mail_sender_mode = "operator"
        try:
            advanced_db.mail_enqueue({"mails": [item(2)], "filterDesc": "x"}, hr2)
            raise AssertionError("operator 模式應拒絕")
        except ValueError as exc:
            check("沒有 Email" in str(exc), "operator 模式：HR 本人沒有 Email → 拒絕")
        config.mail_sender_mode = "fixed"

        # ---- 個人信箱模式
        SENT.clear()
        config.mail_sender_mode = "operator"
        r = advanced_db.mail_enqueue({"mails": [item(1)], "batchId": None, "filterDesc": "個人"}, hr)
        mail_sender.drain()
        check(SENT[0]["from"].endswith("<hr1@corp.example>") and SENT[0]["reply_to"] == "", "operator 模式：寄件人是 HR 本人、沒有 Reply-To")
        config.mail_sender_mode = "fixed"

        # ---- 單封失敗不影響其他封；失敗原因可讀；重排後可寄
        SENT.clear()
        BEHAVIOR["recipient_refused"] = {"e2@corp.example"}
        r = advanced_db.mail_enqueue({"mails": [item(1), item(2), item(3)], "filterDesc": "部分失敗"}, hr)
        out = mail_sender.drain()
        check(out == {"sent": 2, "failed": 1}, f"2 封成功、1 封失敗（{out}）")
        with edutrack_db.connect() as c:
            f = c.execute("SELECT to_email, error_message, html_body FROM mail_queue WHERE batch_id=? AND status='failed'", (r["batchId"],)).fetchone()
        check(f["to_email"] == "e2@corp.example" and "550" in f["error_message"] and f["html_body"] != "", "失敗者保留內文與原因（可重排）")
        BEHAVIOR["recipient_refused"] = set()

        # ---- 連線中斷：該封失敗，重連後繼續
        SENT.clear()
        BEHAVIOR["disconnect_on"] = "e1@corp.example"
        r = advanced_db.mail_enqueue({"mails": [item(1), item(2)], "filterDesc": "中斷"}, hr)
        out = mail_sender.drain()
        check(out["failed"] == 1 and out["sent"] == 1, "連線中斷：該封失敗、其餘繼續寄出")

        # ---- SMTP 連不上：整批標為失敗（可重排），不會卡在寄送中
        BEHAVIOR["connect_error"] = ConnectionRefusedError("refused")
        r = advanced_db.mail_enqueue({"mails": [item(3)], "filterDesc": "連不上"}, hr)
        out = mail_sender.drain()
        check(out == {"sent": 0, "failed": 1}, "SMTP 連不上：標為失敗")
        with edutrack_db.connect() as c:
            row = c.execute("SELECT status, error_message FROM mail_queue WHERE batch_id=?", (r["batchId"],)).fetchone()
        check(row["status"] == "failed" and "SMTP 連線失敗" in row["error_message"], "失敗原因寫明 SMTP 連線失敗")
        BEHAVIOR["connect_error"] = None

        # ---- 逾時未完成的「寄送中」會被重新排入
        with edutrack_db.connect() as c:
            c.execute("UPDATE mail_queue SET status='sending', attempts=1, claimed_at='2000-01-01T00:00:00+00:00' WHERE batch_id=?", (r["batchId"],))
        SENT.clear()
        out = mail_sender.drain()
        check(out["sent"] == 1 and SENT[0]["to"] == "e3@corp.example", "卡在寄送中的信逾時後自動接手寄出")

        # ---- 不是直接寄送模式／設定不完整：drain 什麼都不做
        config.mail_delivery = "worker"
        check(mail_sender.drain() == {"sent": 0, "failed": 0}, "worker 模式下 drain 不動作")
        config.mail_delivery = "direct"

        # ---- HTTP：確認寄送 → 背景直接寄出；狀態端點；取件介面停用
        SENT.clear()
        app = FastAPI()
        app.include_router(routes_v2.router)
        user = {"employeeId": "T-HR1", "role": "hr"}
        app.dependency_overrides[require_hr] = lambda: user
        app.dependency_overrides[get_current_user] = lambda: user
        client = TestClient(app)
        res = client.post("/api/mail/enqueue", json={"mails": [item(1), item(2)], "filterDesc": "HTTP"})
        check(res.status_code == 200 and res.json()["queued"] == 2, "POST /api/mail/enqueue 成功")
        check(len(SENT) == 2, "按下確認寄送後，背景已直接寄出（沒有取件程式）")
        res = client.get(f"/api/mail/queue/{res.json()['batchId']}")
        check(all(x["status"] == "sent" for x in res.json()), "進度端點顯示已寄")
        st = client.get("/api/mail/status").json()
        check(st["delivery"] == "direct" and st["directReady"] and st["workerEnabled"] and st["senderMode"] == "fixed"
              and st["fixedFrom"] == "ai@corp.example" and st["fixedFromName"] == "教育訓練時數管理系統",
              "狀態端點：直接寄送已就緒、寄件人模式為 fixed、帶出顯示名稱")
        config.mail_worker_token = "tok"
        res = client.post("/api/mail/worker/claim", json={"token": "tok", "limit": 1})
        check(res.status_code == 403 and "直接寄送" in res.json()["detail"], "直接寄送模式下取件介面停用")
        config.smtp_host = ""
        st = client.get("/api/mail/status").json()
        check(st["delivery"] == "direct" and not st["directReady"] and "EDUTRACK_SMTP_HOST" in st["directProblem"], "沒設 SMTP 位址 → 狀態回報原因")
        print("ALL PASSED")
    finally:
        smtplib.SMTP = real_smtp
        for k, v in saved.items():
            setattr(config, k, v)
        cleanup()
        edutrack_db.close()


if __name__ == "__main__":
    main()
