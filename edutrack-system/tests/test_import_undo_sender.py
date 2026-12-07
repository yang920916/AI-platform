"""EduTrack v3.6：匯入整批復原、寄件人＝操作者本人、綽號與姓名顯示名冊現值。

直接對 PostgreSQL 跑（不經 HTTP／SSO）。連線設定沿用後端的環境變數
（DB_HOST／DB_PORT／DB_NAME／DB_USER／DB_PASSWORD，schema 預設 edutrack），
所以請對「拋棄式」資料庫執行——測試會寫入並清掉自己建立的 T-* 測試資料，
但仍不要對正式資料庫跑。

用法（專案根目錄，資料庫需已套用 0030、0032）：
    cd edutrack-system && python -m tests.test_import_undo_sender
"""

import json

from backend import advanced_db
from backend.database import edutrack_db

HR = {"employeeId": "T-HR1", "name": "人資甲", "email": "hr1@example.com"}


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("PASS:", msg)


def raises(exc, fn, *a, contains=""):
    try:
        fn(*a)
    except exc as e:
        if contains and contains not in str(e):
            raise AssertionError(f"例外訊息不符：{e}")
        return
    raise AssertionError(f"預期丟出 {exc.__name__}")


def cleanup():
    # 注意：連線層會把 ? 換成 %s，字面 % 要用參數傳，不能直接寫進 SQL
    like = ("T-%",)
    with edutrack_db.connect() as c:
        c.execute("DELETE FROM mail_queue WHERE employee_id LIKE ? OR requested_by LIKE ?", like + like)
        c.execute("DELETE FROM review_logs WHERE employee_id LIKE ?", like)
        c.execute("DELETE FROM notifications WHERE recipient_id LIKE ? OR actor_id LIKE ?", like + like)
        c.execute("DELETE FROM training_records WHERE employee_id LIKE ?", like)
        c.execute("DELETE FROM import_batches WHERE batch_id LIKE ?", ("B-T%",))
        c.execute("DELETE FROM employees WHERE employee_id LIKE ?", like)


def emp(employee_id, name, **kw):
    return edutrack_db.upsert_employee({"employeeId": employee_id, "name": name, "dept": "測試課",
                                        "position": "S025組員", "hireDate": "2020-01-01", **kw})


def row(employee_id, hours, title, date="2026-03-10", category="internal"):
    return {"employeeId": employee_id, "category": category, "hours": hours, "minutes": 0,
            "trainingDate": date, "title": title, "attendance": "present"}


def main():
    cleanup()
    try:
        # ---- 綽號與姓名
        emp("T-HR1", "阿需", role="hr", email="hr1@example.com", nickname="  阿需  ")
        e2 = emp("T-E2", "同仁二", email="e2@example.com")
        e3 = emp("T-E3", "同仁三", historyBaseHours=72.6, historyBaseYear=2026)
        check(edutrack_db.get_employee("T-HR1")["nickname"] == "阿需", "綽號 trim 後儲存")
        check(e2["nickname"] == "", "未帶綽號＝空字串")
        emp("T-HR1", "阿需", email="hr1@example.com")
        check(edutrack_db.get_employee("T-HR1")["nickname"] == "阿需", "更新時沒帶綽號＝不變")
        emp("T-E2", "同仁二", nickname="")
        check(edutrack_db.get_employee("T-E2")["nickname"] == "", "帶空字串＝清除")
        edutrack_db.get_or_create_employee("T-NEW", "王新", "employee", nickname="阿新", email="New@Example.com")
        n = edutrack_db.get_employee("T-NEW")
        check((n["name"], n["nickname"], n["email"]) == ("王新", "阿新", "new@example.com"),
              "SSO 自動建檔：name＝本名、IAM 顯示名稱記為綽號、信箱小寫")
        edutrack_db.get_or_create_employee("T-NEW2", "同仁甲", "employee", nickname="同仁甲", email="not-an-email")
        n2 = edutrack_db.get_employee("T-NEW2")
        check((n2["nickname"], n2["email"]) == ("", ""), "顯示名稱與本名相同時不記綽號；格式不正確的信箱不寫入")

        # ---- 匯入（兩段送出，同一批次）→ 登記一次
        bid = "B-T1-0001-aaaa"
        meta = {"fileName": "月報.xlsx", "mode": "月報表・補差額",
                "baseResets": [{"employeeId": "T-E3", "hours": 72.6, "year": 2026}]}
        advanced_db.ensure_import_batch(bid, meta, HR)
        c1, s1 = edutrack_db.import_records([row("T-E2", 3, "課A"), row("T-E3", 6, "課B")], bid)
        advanced_db.ensure_import_batch(bid, {"fileName": "不該覆蓋.xlsx"}, HR)
        c2, s2 = edutrack_db.import_records([row("T-E2", 2, "課C"), row("T-E2", 3, "課A")], bid)   # 後者重複
        check((c1, s1, c2, s2) == (2, 0, 1, 1), "匯入 3 筆、略過 1 筆重複")
        # 前端匯入後把歷史基數歸零
        edutrack_db.upsert_employee({"employeeId": "T-E3", "historyBaseHours": 0})
        with edutrack_db.connect() as c:
            check(c.execute("SELECT COUNT(*) n FROM import_batches WHERE batch_id=?", (bid,)).fetchone()["n"] == 1, "同批次只登記一列")
            check(c.execute("SELECT file_name FROM import_batches WHERE batch_id=?", (bid,)).fetchone()["file_name"] == "月報.xlsx", "第一次登記為準")

        batches = advanced_db.list_import_batches()
        b = next(x for x in batches if x["batchId"] == bid)
        check((b["count"], b["employees"], b["hours"], b["status"], b["baseResetCount"], b["operatorName"]) ==
              (3, 2, 11.0, "active", 1, "人資甲"), "批次清單彙總：3 筆／2 人／11 小時／1 位基數")
        check(edutrack_db.get_employee("T-E2")["totalApproved"] == 5.0, "匯入後累計時數 +5")

        # ---- 復原
        res = advanced_db.undo_import_batch(bid, HR)
        check((res["removed"], res["kept"], res["employees"], res["hours"], res["restoredBases"]) == (3, 0, 2, 11.0, 1),
              "復原：刪 3 筆、保留 0、2 人、11 小時、還原 1 位歷史基數")
        check(edutrack_db.get_employee("T-E2")["totalApproved"] == 0.0, "累計時數扣回")
        e3 = edutrack_db.get_employee("T-E3")
        check(e3["historyBaseHours"] == 72.6 and e3["historyBaseYear"] == 2026, "歷史基數還原")
        b = next(x for x in advanced_db.list_import_batches() if x["batchId"] == bid)
        check((b["status"], b["count"], b["undoneCount"], b["undoneByName"]) == ("undone", 0, 3, "人資甲"), "批次標為已復原")
        raises(ValueError, advanced_db.undo_import_batch, bid, HR, contains="已經復原")
        raises(LookupError, advanced_db.undo_import_batch, "B-T9-9999-zzzz", HR, contains="查無")
        raises(ValueError, advanced_db.undo_import_batch, "oops", HR, contains="不正確")
        c3, _ = edutrack_db.import_records([row("T-E2", 3, "課A")], "B-T2-0002-bbbb")
        check(c3 == 1, "復原後同一列可重新匯入（不會被當成重複）")

        # ---- 舊批次（沒有登記列）也能列出與復原；審核過／有附件的保留
        old = "B-T3-0003-cccc"
        edutrack_db.import_records([row("T-E2", 1, "舊1", "2026-04-01"), row("T-E2", 1, "舊2", "2026-04-02"),
                                    row("T-E2", 1, "舊3", "2026-04-03")], old)
        with edutrack_db.connect() as c:
            ids = [r["record_id"] for r in c.execute(
                "SELECT record_id FROM training_records WHERE import_batch_id=? ORDER BY title", (old,)).fetchall()]
            c.execute("UPDATE training_records SET reviewer_id='T-HR1' WHERE record_id=?", (ids[0],))
            c.execute("""INSERT INTO attachments (attachment_id,record_id,employee_id,file_name,mime_type,size_kb,file_path,uploaded_at)
                         VALUES ('A-T-1',?,'T-E2','a.pdf','application/pdf',1,'x','2026-04-04')""", (ids[1],))
        ob = next(x for x in advanced_db.list_import_batches() if x["batchId"] == old)
        check(ob["operatorName"] == "" and ob["count"] == 3, "舊批次無登記列也會列出")
        res = advanced_db.undo_import_batch(old, HR)
        check((res["removed"], res["kept"]) == (1, 2), "審核過與有附件的保留，其餘刪除")
        with edutrack_db.connect() as c:
            c.execute("DELETE FROM attachments WHERE attachment_id='A-T-1'")

        # ---- 歷史姓名顯示名冊現值（快照不動）
        rec_id = edutrack_db.import_records([row("T-E2", 2, "審核用", "2026-05-01")], "B-T4-0004-dddd")
        with edutrack_db.connect() as c:
            r = c.execute("SELECT record_id FROM training_records WHERE title='審核用'").fetchone()
            c.execute("""UPDATE training_records SET reviewer_id='T-HR1', reviewer_name='阿需' WHERE record_id=?""", (r["record_id"],))
            c.execute("""INSERT INTO review_logs (log_id,submission_id,record_id,employee_id,employee_name,title,category,
                         reviewer_id,reviewer_name,action,claimed_hours,approved_before,approved_after,reason,created_at)
                         VALUES ('L-T-1','S-T','R-T','T-E2','同仁二','審核用','internal','T-HR1','阿需','approved',2,0,2,'','2026-05-02')""")
            c.execute("""INSERT INTO notifications (notification_id,recipient_id,type,record_id,title,message,actor_id,actor_name,created_at)
                         VALUES ('N-T-1','T-E2','review_result','','審核結果','x','T-HR1','阿需','2026-05-02')""")
        edutrack_db.upsert_employee({"employeeId": "T-HR1", "name": "王需要"})     # 名冊改正為本名
        rec = next(x for x in edutrack_db.list_records_by_employee("T-E2") if x["title"] == "審核用")
        check(rec["reviewerName"] == "王需要", "訓練紀錄的審核人顯示名冊現值")
        check(edutrack_db.get_record(rec["recordId"])["reviewerName"] == "王需要", "單筆查詢同樣顯示現值")
        log = next(x for x in advanced_db.list_review_logs() if x["logId"] == "L-T-1")
        check(log["reviewerName"] == "王需要", "審核紀錄的審核人顯示現值")
        check(advanced_db.list_notifications("T-E2")[0]["actorName"] == "王需要", "通知的觸發人顯示現值")
        with edutrack_db.connect() as c:
            check(c.execute("SELECT reviewer_name FROM training_records WHERE record_id=?", (rec["recordId"],)).fetchone()["reviewer_name"] == "阿需",
                  "資料庫裡的快照不動")

        # ---- 寄信：寄件人＝操作者本人
        hr = edutrack_db.get_employee("T-HR1")
        item = {"employeeId": "T-E2", "kind": "personal", "subject": "s", "html": "<p>x</p>", "text": "x",
                "fromEmail": "attacker@evil.com"}
        r = advanced_db.mail_enqueue({"mails": [item], "filterDesc": "測試"}, hr)
        check(r["queued"] == 1, "排入 1 封")
        with edutrack_db.connect() as c:
            q = c.execute("SELECT from_email, from_name, to_email FROM mail_queue WHERE batch_id=?", (r["batchId"],)).fetchone()
        check((q["from_email"], q["from_name"], q["to_email"]) == ("hr1@example.com", "王需要", "e2@example.com"),
              "寄件人＝操作者名冊 Email／姓名，忽略前端傳入")
        rows = advanced_db.mail_rows(r["batchId"], "T-HR1")
        check(rows[0]["fromEmail"] == "hr1@example.com", "寄送紀錄含寄件人")
        check(advanced_db.mail_batches("T-HR1")[0]["fromEmail"] == "hr1@example.com", "批次清單含寄件人")

        noemail = emp("T-HR2", "人資乙", role="hr")
        raises(ValueError, advanced_db.mail_enqueue, {"mails": [item]}, noemail, contains="沒有 Email")
        raises(ValueError, advanced_db.mail_enqueue, {"mails": [item], "test": True}, noemail, contains="沒有 Email")
        bad = emp("T-HR2", "人資乙", email="not-an-email")
        raises(ValueError, advanced_db.mail_enqueue, {"mails": [item]}, bad, contains="格式不正確")
        with edutrack_db.connect() as c:
            check(c.execute("SELECT COUNT(*) n FROM mail_queue WHERE requested_by='T-HR2'").fetchone()["n"] == 0, "被拒絕時佇列沒有增加")

        print("ALL PASSED")
    finally:
        cleanup()
        edutrack_db.close()


if __name__ == "__main__":
    main()
