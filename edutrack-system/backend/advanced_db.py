"""EduTrack P1-P6 增量資料操作。

舊版 database.py 的單筆 API 保留；本模組只提供新版申報單、逐筆審核、
通知、設定、MIS 與郵件佇列，讓既有呼叫端可繼續運作。
"""

import json
import re
import secrets
from datetime import datetime, timezone, timedelta

from backend.calc import gen_id, month_of, time_to_hours
from backend.config import config
from backend.database import edutrack_db

SUBMIT_CATEGORIES = {"e_learning", "self_study", "sports"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def real_date(value: str) -> bool:
    try:
        datetime.strptime(str(value), "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False


def settings() -> dict:
    with edutrack_db.connect() as conn:
        rows = conn.execute("SELECT key,value FROM settings").fetchall()
        rank = conn.execute(
            "SELECT rank_code,annual_courses,is_manager,effective_year FROM rank_targets ORDER BY rank_code,effective_year"
        ).fetchall()
    values = {r["key"]: r["value"] for r in rows}
    return {
        "targetYear": int(values.get("targetYear", 2026)),
        "hoursPerCourse": float(values.get("hoursPerCourse", 3)),
        "selfSportsCapPct": float(values.get("selfSportsCapPct", 50)),
        "rankTargets": [{
            "rankCode": r["rank_code"], "annualCourses": float(r["annual_courses"]),
            "isManager": bool(r["is_manager"]), "effectiveYear": int(r["effective_year"]),
        } for r in rank],
        "mailSender": values.get("mailSender", ""),
        "mailAppUrl": values.get("mailAppUrl", ""),
    }


def add_notification(recipient_id: str, kind: str, record_id: str, title: str,
                     message: str, actor: dict, conn=None) -> None:
    def write(c):
        c.execute(
            """INSERT INTO notifications
               (notification_id,recipient_id,type,record_id,title,message,actor_id,actor_name,created_at,read_at)
               VALUES (?,?,?,?,?,?,?,?,?,NULL)""",
            (gen_id("N"), recipient_id, kind, record_id or "", title, message,
             actor["employeeId"], actor.get("name") or actor["employeeId"], now_iso()),
        )
    if conn is not None:
        write(conn)
    else:
        with edutrack_db.connect() as c:
            write(c)


def list_notifications(employee_id: str) -> list[dict]:
    with edutrack_db.connect() as conn:
        # 觸發人姓名顯示名冊現值（本名）；通知內文是寫入當下的文字，不改
        rows = conn.execute(
            """SELECT n.*, COALESCE(NULLIF(e.name,''), n.actor_name) AS cur_actor_name
               FROM notifications n LEFT JOIN employees e ON e.employee_id = n.actor_id
               WHERE n.recipient_id=? ORDER BY n.created_at DESC LIMIT 50""",
            (employee_id,),
        ).fetchall()
    return [{
        "notificationId": r["notification_id"], "recipientId": r["recipient_id"],
        "type": r["type"], "recordId": r["record_id"], "title": r["title"],
        "message": r["message"], "actorId": r["actor_id"], "actorName": r["cur_actor_name"],
        "createdAt": r["created_at"], "readAt": r["read_at"],
    } for r in rows]


def mark_notifications(employee_id: str, ids: list[str] | None) -> None:
    with edutrack_db.connect() as conn:
        if ids:
            conn.execute(
                "UPDATE notifications SET read_at=? WHERE recipient_id=? AND notification_id=ANY(?) AND read_at IS NULL",
                (now_iso(), employee_id, ids),
            )
        else:
            conn.execute(
                "UPDATE notifications SET read_at=? WHERE recipient_id=? AND read_at IS NULL",
                (now_iso(), employee_id),
            )


def create_submission(employee: dict, submission_id: str, lines: list[dict]) -> list[dict]:
    if not re.fullmatch(r"S-[A-Za-z0-9-]{6,60}", submission_id or ""):
        raise ValueError("申報單編號不正確")
    if not lines:
        raise ValueError("請至少新增一筆訓練")
    for i, line in enumerate(lines, 1):
        if line.get("category") not in SUBMIT_CATEGORIES:
            raise ValueError(f"第 {i} 筆：不支援的訓練類別")
        if not str(line.get("title") or "").strip():
            raise ValueError(f"第 {i} 筆：請輸入活動名稱")
        if not real_date(line.get("trainingDate")):
            raise ValueError(f"第 {i} 筆：訓練日期不正確")
        hours, minutes = float(line.get("hours") or 0), float(line.get("minutes") or 0)
        if hours < 0 or hours != int(hours) or minutes < 0 or minutes >= 60 or minutes != int(minutes):
            raise ValueError(f"第 {i} 筆：小時須為整數，分鐘須為 0–59")
        if time_to_hours(hours, minutes) <= 0:
            raise ValueError(f"第 {i} 筆：時數需大於 0")

    created: list[str] = []
    with edutrack_db.connect() as conn:
        if conn.execute("SELECT 1 FROM training_records WHERE submission_id=?", (submission_id,)).fetchone():
            raise ValueError("此申報單已送出，請勿重複送出")
        categories = {line["category"] for line in lines}
        attached = {r["category"] for r in conn.execute(
            "SELECT DISTINCT category FROM attachments WHERE submission_id=? AND employee_id=?",
            (submission_id, employee["employeeId"]),
        ).fetchall()}
        missing = categories - attached
        if missing:
            raise ValueError("請先上傳證明附件：" + "、".join(sorted(missing)))
        total = 0.0
        now = now_iso()
        for line in lines:
            record_id = gen_id("R")
            claimed = time_to_hours(line.get("hours", 0), line.get("minutes", 0))
            total += claimed
            conn.execute(
                """INSERT INTO training_records
                   (record_id,employee_id,employee_name,title,category,training_date,training_month,
                    hours,minutes,total_hours,attendance,status,description,reviewer_id,reviewer_name,
                    reviewed_at,review_comment,folder_path,merged_pdf_path,source,created_at,
                    submission_id,approved_hours,import_batch_id,external_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?, 'present','pending',?,'','',NULL,'',NULL,NULL,'user',?, ?,0,'','')""",
                (record_id, employee["employeeId"], employee["name"], line["title"].strip(),
                 line["category"], line["trainingDate"], month_of(line["trainingDate"]),
                 int(line.get("hours") or 0), int(line.get("minutes") or 0), claimed,
                 line.get("description") or "", now, submission_id),
            )
            created.append(record_id)
        conn.execute(
            "UPDATE employees SET total_pending=total_pending+?,updated_at=? WHERE employee_id=?",
            (total, now, employee["employeeId"]),
        )
        hrs = conn.execute("SELECT * FROM employees WHERE role='hr' AND status<>'停用'").fetchall()
        first = created[0]
        for hr in hrs:
            if hr["employee_id"] != employee["employeeId"]:
                add_notification(hr["employee_id"], "review_submitted", first, "新的審核申請",
                    f"{employee['name']}（{employee['employeeId']}）申報 {len(lines)} 筆訓練、共 {round(total,2)} 小時，待審核",
                    employee, conn)
    return [edutrack_db.get_record(rid) for rid in created]


def get_submission(key: str) -> list[dict]:
    with edutrack_db.connect() as conn:
        row = conn.execute(
            "SELECT submission_id FROM training_records WHERE submission_id=? OR record_id=? LIMIT 1", (key, key)
        ).fetchone()
        if not row:
            return []
        rows = conn.execute(
            "SELECT * FROM training_records WHERE submission_id=? ORDER BY created_at,record_id",
            (row["submission_id"],),
        ).fetchall()
    return edutrack_db._hydrate([edutrack_db._row_to_record(r) for r in rows])


def review_records(decisions: list[dict], reviewer: dict) -> list[dict]:
    if not decisions:
        raise ValueError("沒有審核項目")
    ids = [d["recordId"] for d in decisions]
    if len(set(ids)) != len(ids):
        raise ValueError("審核項目重複")
    updated_ids: list[str] = []
    notices: dict[str, list[str]] = {}
    with edutrack_db.connect() as conn:
        rows = conn.execute("SELECT * FROM training_records WHERE record_id=ANY(?) FOR UPDATE", (ids,)).fetchall()
        by_id = {r["record_id"]: r for r in rows}
        if len(by_id) != len(ids):
            raise LookupError("部分紀錄不存在")
        for d in decisions:
            row = by_id[d["recordId"]]
            if row["employee_id"] == reviewer["employeeId"]:
                raise PermissionError("不可審核自己的申報")
            decision = d["decision"]
            reason = str(d.get("reason") or "").strip()
            claimed = float(row["total_hours"] or 0)
            before = float(row.get("approved_hours") or 0)
            if decision == "approved":
                approved, status = claimed, "approved"
            elif decision == "partial":
                approved, status = float(d.get("approvedHours") or 0), "partial"
                if not (0 < approved < claimed) or not reason:
                    raise ValueError("部分認可需填寫小於申報時數的核定時數與原因")
            elif decision == "rejected":
                approved, status = 0, "rejected"
                if not reason:
                    raise ValueError("駁回需填寫原因")
            else:
                raise ValueError("未知的審核結果")
            if row["status"] != "pending" and not reason:
                raise ValueError("修改已審結果需填寫原因")
            now = now_iso()
            conn.execute(
                """UPDATE training_records SET status=?,approved_hours=?,reviewer_id=?,reviewer_name=?,
                   reviewed_at=?,review_comment=? WHERE record_id=?""",
                (status, approved, reviewer["employeeId"], reviewer["name"], now, reason, row["record_id"]),
            )
            pending_delta = claimed if row["status"] == "pending" else 0
            conn.execute(
                """UPDATE employees SET total_pending=GREATEST(0,total_pending-?),
                   total_approved=GREATEST(0,total_approved+?),updated_at=? WHERE employee_id=?""",
                (pending_delta, approved-before, now, row["employee_id"]),
            )
            action = status if row["status"] == "pending" else "revised"
            conn.execute(
                """INSERT INTO review_logs
                   (log_id,submission_id,record_id,employee_id,employee_name,title,category,
                    reviewer_id,reviewer_name,action,claimed_hours,approved_before,approved_after,reason,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (gen_id("L"), row["submission_id"], row["record_id"], row["employee_id"],
                 row["employee_name"], row["title"], row["category"], reviewer["employeeId"],
                 reviewer["name"], action, claimed, before, approved, reason, now),
            )
            updated_ids.append(row["record_id"])
            notices.setdefault(row["employee_id"], []).append(f"{row['title']}：{status}")
        for employee_id, parts in notices.items():
            add_notification(employee_id, "review_result", updated_ids[0], "審核結果",
                             "；".join(parts), reviewer, conn)
    return [edutrack_db.get_record(rid) for rid in updated_ids]


def list_review_logs() -> list[dict]:
    with edutrack_db.connect() as conn:
        # 同仁／審核人姓名顯示名冊現值（本名）；review_logs 裡的快照不動，保留稽核原貌
        rows = conn.execute(
            """SELECT l.*,
                      COALESCE(NULLIF(e.name,''), l.employee_name) AS cur_employee_name,
                      COALESCE(NULLIF(r.name,''), l.reviewer_name) AS cur_reviewer_name
               FROM review_logs l
               LEFT JOIN employees e ON e.employee_id = l.employee_id
               LEFT JOIN employees r ON r.employee_id = l.reviewer_id
               ORDER BY l.created_at DESC"""
        ).fetchall()
    return [{
        "logId": r["log_id"], "submissionId": r["submission_id"], "recordId": r["record_id"],
        "employeeId": r["employee_id"], "employeeName": r["cur_employee_name"], "title": r["title"],
        "category": r["category"], "reviewerId": r["reviewer_id"], "reviewerName": r["cur_reviewer_name"],
        "action": r["action"], "claimedHours": float(r["claimed_hours"]),
        "approvedBefore": float(r["approved_before"]), "approvedAfter": float(r["approved_after"]),
        "reason": r["reason"], "createdAt": r["created_at"],
    } for r in rows]


def mis_sync(rows: list[dict], trigger: str, actor_id: str) -> dict:
    """P5：以 externalId 冪等新增／更新／取消 MIS 紀錄。"""
    if not rows or len(rows) > 500:
        raise ValueError("MIS 同步筆數須為 1–500")
    run_id = f"M-{int(datetime.now().timestamp()*1000)}-{secrets.token_hex(2)}"
    result = {"runId": run_id, "total": len(rows), "created": 0, "updated": 0,
              "adopted": 0, "unchanged": 0, "cancelled": 0, "failed": 0,
              "unmatched": [], "errors": []}
    allowed = {"internal", "external", "article", "reflection", "instructor"}
    with edutrack_db.connect() as conn:
        for index, item in enumerate(rows, 1):
            ext = str(item.get("externalId") or "").strip()
            emp_id = str(item.get("employeeId") or "").strip().upper()
            try:
                if not ext:
                    raise ValueError("缺少 externalId")
                existing = conn.execute("SELECT * FROM training_records WHERE external_id=? FOR UPDATE", (ext,)).fetchone()
                if item.get("cancelled"):
                    if not existing:
                        result["unchanged"] += 1
                        continue
                    before = float(existing.get("approved_hours") or 0)
                    if existing["status"] == "rejected" and existing["review_comment"] == "MIS 已取消":
                        result["unchanged"] += 1
                        continue
                    now = now_iso()
                    conn.execute(
                        """UPDATE training_records SET status='rejected',approved_hours=0,
                           review_comment='MIS 已取消',reviewed_at=? WHERE record_id=?""",
                        (now, existing["record_id"]),
                    )
                    conn.execute(
                        "UPDATE employees SET total_approved=GREATEST(0,total_approved-?),updated_at=? WHERE employee_id=?",
                        (before, now, existing["employee_id"]),
                    )
                    result["cancelled"] += 1
                    continue
                emp = conn.execute("SELECT * FROM employees WHERE employee_id=?", (emp_id,)).fetchone()
                if not emp:
                    result["unmatched"].append(emp_id)
                    raise ValueError("查無工號")
                category = str(item.get("category") or "")
                if category not in allowed:
                    raise ValueError("MIS 不可匯入此類別")
                date = str(item.get("trainingDate") or "")
                if not real_date(date):
                    raise ValueError("日期不正確")
                title = str(item.get("title") or "").strip()
                if not title:
                    raise ValueError("缺少活動名稱")
                total = time_to_hours(item.get("hours", 0), item.get("minutes", 0))
                if total <= 0:
                    raise ValueError("時數需大於 0")
                attendance = "absent" if item.get("attendance") == "absent" else "present"
                approved = total if attendance == "present" else 0
                now = now_iso()
                if existing:
                    old = float(existing.get("approved_hours") or 0)
                    signature = (existing["employee_id"], existing["category"], existing["title"],
                                 existing["training_date"], float(existing["total_hours"]), existing["attendance"])
                    incoming = (emp_id, category, title, date, float(total), attendance)
                    if signature == incoming and existing["status"] == "approved":
                        result["unchanged"] += 1
                        continue
                    conn.execute(
                        """UPDATE training_records SET employee_id=?,employee_name=?,title=?,category=?,
                           training_date=?,training_month=?,hours=?,minutes=?,total_hours=?,attendance=?,
                           status='approved',approved_hours=?,review_comment='',reviewed_at=?,source='mis'
                           WHERE record_id=?""",
                        (emp_id, emp["name"], title, category, date, month_of(date), int(total),
                         round((total-int(total))*60), total, attendance, approved, now, existing["record_id"]),
                    )
                    if existing["employee_id"] == emp_id:
                        conn.execute(
                            "UPDATE employees SET total_approved=GREATEST(0,total_approved+?),updated_at=? WHERE employee_id=?",
                            (approved-old, now, emp_id),
                        )
                    else:
                        conn.execute("UPDATE employees SET total_approved=GREATEST(0,total_approved-?),updated_at=? WHERE employee_id=?",
                                     (old, now, existing["employee_id"]))
                        conn.execute("UPDATE employees SET total_approved=total_approved+?,updated_at=? WHERE employee_id=?",
                                     (approved, now, emp_id))
                    result["updated"] += 1
                else:
                    adopted = conn.execute(
                        """SELECT * FROM training_records WHERE employee_id=? AND training_date=? AND category=?
                           AND lower(trim(title))=lower(trim(?)) AND ABS(total_hours-?)<0.01
                           AND source='hr_import' AND external_id='' LIMIT 1 FOR UPDATE""",
                        (emp_id, date, category, title, total),
                    ).fetchone()
                    if adopted:
                        conn.execute("UPDATE training_records SET external_id=?,source='mis',import_batch_id=? WHERE record_id=?",
                                     (ext, run_id, adopted["record_id"]))
                        result["adopted"] += 1
                    else:
                        record_id = gen_id("R")
                        conn.execute(
                            """INSERT INTO training_records
                               (record_id,employee_id,employee_name,title,category,training_date,training_month,
                                hours,minutes,total_hours,attendance,status,description,reviewer_id,reviewer_name,
                                reviewed_at,review_comment,folder_path,merged_pdf_path,source,created_at,
                                submission_id,approved_hours,import_batch_id,external_id)
                               VALUES (?,?,?,?,?,?,?,?,?,?,?,'approved','','','',?,'',NULL,NULL,'mis',?,'',?,?,?)""",
                            (record_id, emp_id, emp["name"], title, category, date, month_of(date), int(total),
                             round((total-int(total))*60), total, attendance, now, now, approved, run_id, ext),
                        )
                        conn.execute("UPDATE employees SET total_approved=total_approved+?,updated_at=? WHERE employee_id=?",
                                     (approved, now, emp_id))
                        result["created"] += 1
            except (ValueError, TypeError) as exc:
                result["failed"] += 1
                result["errors"].append({"row": index, "externalId": ext, "message": str(exc)})
        conn.execute(
            """INSERT INTO mis_sync_runs
               (run_id,trigger_type,actor_id,received,inserted,updated,cancelled,unchanged,adopted,rejected,
                missing_employees,errors,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, trigger, actor_id, result["total"], result["created"], result["updated"],
             result["cancelled"], result["unchanged"], result["adopted"], result["failed"],
             ",".join(sorted(set(result["unmatched"]))), json.dumps(result["errors"], ensure_ascii=False), now_iso()),
        )
    return result


def mis_runs() -> list[dict]:
    with edutrack_db.connect() as conn:
        rows = conn.execute("SELECT * FROM mis_sync_runs ORDER BY created_at DESC LIMIT 100").fetchall()
    return [{"runId": r["run_id"], "startedAt": r["created_at"], "trigger": r["trigger_type"],
             "operator": r["actor_id"], "total": r["received"], "created": r["inserted"],
             "updated": r["updated"], "adopted": r["adopted"], "unchanged": r["unchanged"],
             "cancelled": r["cancelled"], "failed": r["rejected"],
             "unmatched": r["missing_employees"], "errors": r["errors"]} for r in rows]


def mail_enqueue(body: dict, requester: dict) -> dict:
    mails = body.get("mails") or []
    if not mails or len(mails) > 200:
        raise ValueError("郵件數量須為 1–200")
    is_test = body.get("test") is True
    if is_test and len(mails) != 1:
        raise ValueError("測試信一次只能寄 1 封")
    # 寄件人＝按下寄送的操作者本人：取名冊上的最新 Email／姓名（呼叫端傳入的 requester 就是從資料庫讀的），
    # 不接受前端傳入；沒有（或格式不正確的）Email 就整批拒絕，不會改用共用／預設寄件人。
    # 固定寄件人模式（寄件地址是系統信箱）不要求操作者有 Email；其他模式一律要求。
    from_email = str(requester.get("email") or "").strip().lower()
    fixed_sender = config.mail_sender_mode == "fixed" and bool(config.mail_fixed_from)
    if fixed_sender:
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", from_email):
            from_email = ""
    else:
        if not from_email:
            raise ValueError("寄件人是您本人的名冊信箱，但您的名冊沒有 Email，請先到「同仁時數與課程指標」補上後再寄")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", from_email):
            raise ValueError(f"您的名冊 Email 格式不正確：{from_email}")
    from_name = str(requester.get("name") or requester["employeeId"])
    supplied_batch = str(body.get("batchId") or "").strip()
    if supplied_batch and not re.fullmatch(r"MB-\d{10,}-[A-Za-z0-9]{4,12}", supplied_batch):
        raise ValueError("郵件批次編號格式不正確")
    batch_id = supplied_batch or f"MB-{int(datetime.now().timestamp()*1000)}-{secrets.token_hex(2)}"
    queued, skipped, rejected = 0, 0, []
    with edutrack_db.connect() as conn:
        owner = conn.execute(
            "SELECT requested_by FROM mail_queue WHERE batch_id=? LIMIT 1", (batch_id,)
        ).fetchone()
        if owner and owner["requested_by"] != requester["employeeId"]:
            raise ValueError("此批次由其他人建立，不能追加")
        for item in mails:
            requested_id = str(item.get("employeeId") or "").strip().upper()
            emp_id = requester["employeeId"] if is_test else requested_id
            emp = conn.execute("SELECT * FROM employees WHERE employee_id=?", (emp_id,)).fetchone()
            if not emp:
                rejected.append({"employeeId": requested_id or emp_id, "message": "查無此工號"})
                continue
            if not is_test and emp["status"] == "停用":
                rejected.append({"employeeId": emp_id, "message": "帳號已停用"})
                continue
            email = str(emp.get("email") or "").strip()
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                message = "您的名冊沒有有效 Email，無法寄測試信" if is_test else "名冊沒有有效 Email"
                rejected.append({"employeeId": emp_id, "message": message})
                continue
            if conn.execute("SELECT 1 FROM mail_queue WHERE batch_id=? AND employee_id=?", (batch_id, emp_id)).fetchone():
                skipped += 1
                continue
            kind = item.get("kind")
            if kind not in {"personal", "manager"}:
                rejected.append({"employeeId": emp_id, "message": "信件版本不正確"})
                continue
            subject = str(item.get("subject") or "").replace("\r", " ").replace("\n", " ").strip()[:200]
            html, text = str(item.get("html") or ""), str(item.get("text") or "")
            if not subject or not html or len(html) > 49000:
                rejected.append({"employeeId": emp_id, "message": "郵件內容不正確"})
                continue
            now = now_iso()
            conn.execute(
                """INSERT INTO mail_queue
                   (mail_id,batch_id,employee_id,employee_name,to_email,kind,subject,html_body,text_body,
                    status,is_test,filter_summary,requested_by,requested_by_name,created_at,claimed_at,
                    claim_id,attempts,sent_at,error_message,updated_at,from_email,from_name)
                   VALUES (?,?,?,?,?,?,?,?,?,'queued',?,?,?,?,?,NULL,'',0,NULL,'',?,?,?)""",
                (gen_id("ML"), batch_id, emp_id, emp["name"], email, kind,
                 ("【測試】" if is_test and not subject.startswith("【測試】") else "") + subject,
                 html, text[:49000], is_test, str(body.get("filterDesc") or "")[:300],
                 requester["employeeId"], requester["name"], now, now, from_email, from_name),
            )
            queued += 1
    return {"batchId": batch_id, "queued": queued, "skipped": skipped,
            "rejected": rejected, "test": is_test}


def mark_mail_worker_seen(conn) -> str:
    seen = now_iso()
    conn.execute(
        """INSERT INTO settings(key,value,description,updated_at)
           VALUES ('mailWorkerLastSeen',?,'郵件取件程式最後連線時間',?)
           ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=EXCLUDED.updated_at""",
        (seen, seen),
    )
    return seen


def mail_batches(requester_id: str) -> list[dict]:
    with edutrack_db.connect() as conn:
        rows = conn.execute(
            """SELECT batch_id,MIN(created_at) created_at,MIN(requested_by_name) requested_by_name,
               MIN(filter_summary) filter_summary,MIN(from_email) from_email,BOOL_OR(is_test) is_test,COUNT(*) total,
               COUNT(*) FILTER(WHERE status='queued') queued,COUNT(*) FILTER(WHERE status='sending') sending,
               COUNT(*) FILTER(WHERE status='sent') sent,COUNT(*) FILTER(WHERE status='failed') failed,
               COUNT(*) FILTER(WHERE status='cancelled') cancelled,
               COUNT(*) FILTER(WHERE kind='personal') personal,COUNT(*) FILTER(WHERE kind='manager') manager
               FROM mail_queue WHERE requested_by=? GROUP BY batch_id ORDER BY MIN(created_at) DESC""",
            (requester_id,),
        ).fetchall()
    return [{
        "batchId": r["batch_id"], "createdAt": r["created_at"], "createdBy": requester_id,
        "createdByName": r["requested_by_name"], "fromEmail": r["from_email"] or "",
        "filterDesc": r["filter_summary"],
        "isTest": bool(r["is_test"]), "total": r["total"],
        "queued": r["queued"], "sending": r["sending"], "sent": r["sent"],
        "failed": r["failed"], "cancelled": r["cancelled"], "personal": r["personal"], "manager": r["manager"],
    } for r in rows]


def mail_rows(batch_id: str, requester_id: str) -> list[dict]:
    with edutrack_db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM mail_queue WHERE batch_id=? AND requested_by=? ORDER BY created_at", (batch_id, requester_id)
        ).fetchall()
    return [{
        "mailId": r["mail_id"], "batchId": r["batch_id"], "employeeId": r["employee_id"],
        "employeeName": r["employee_name"], "toEmail": r["to_email"], "kind": r["kind"],
        "subject": r["subject"], "status": r["status"], "isTest": bool(r["is_test"]),
        "attempts": r["attempts"], "createdAt": r["created_at"], "claimedAt": r["claimed_at"] or "",
        "sentAt": r["sent_at"] or "", "lastError": r["error_message"],
        "fromEmail": r.get("from_email") or "",
    } for r in rows]


# ---------------------------------------------------------------------------
# 訓練紀錄匯入批次：整批查看與復原（對應 GAS 版 Records.gs 的 listImportBatches_／undoImportBatch_）
# ---------------------------------------------------------------------------

IMPORT_BATCH_RE = re.compile(r"B-[A-Za-z0-9-]{6,60}")


def _clean_base_resets(raw) -> list[dict]:
    out = []
    for item in (raw or [])[:2000]:
        if not isinstance(item, dict):
            continue
        employee_id = str(item.get("employeeId") or "").strip().upper()
        try:
            hours = round(float(item.get("hours")), 2)
            year = int(item.get("year") or 0)
        except (TypeError, ValueError):
            continue
        if employee_id and hours >= 0:
            out.append({"employeeId": employee_id, "hours": hours, "year": year})
    return out


def ensure_import_batch(batch_id: str, meta: dict | None, operator: dict) -> None:
    """登記一次匯入批次（同批次分多次送出時只在第一次登記）。baseResets 是匯入時
    會被歸零的歷史基數，復原時依它還原。批次編號不是 B-… 格式就不登記。"""
    if not batch_id or not IMPORT_BATCH_RE.fullmatch(batch_id):
        return
    meta = meta or {}
    with edutrack_db.connect() as conn:
        conn.execute(
            """INSERT INTO import_batches
               (batch_id,created_at,operator_id,operator_name,file_name,mode,base_resets,status)
               VALUES (?,?,?,?,?,?,?,'active') ON CONFLICT (batch_id) DO NOTHING""",
            (batch_id, now_iso(), operator["employeeId"], operator.get("name") or operator["employeeId"],
             str(meta.get("fileName") or "")[:200], str(meta.get("mode") or "")[:60],
             json.dumps(_clean_base_resets(meta.get("baseResets")), ensure_ascii=False)),
        )


def list_import_batches() -> list[dict]:
    """HR 匯入的批次清單（新 → 舊）。筆數／人數／時數由訓練紀錄即時彙總（復原後歸 0），
    import_batches 只補來源檔名、操作者與狀態；沒有登記列的舊批次也會列出。"""
    with edutrack_db.connect() as conn:
        agg = conn.execute(
            """SELECT import_batch_id AS batch_id, COUNT(*) AS n, COUNT(DISTINCT employee_id) AS emps,
                      COALESCE(SUM(approved_hours),0) AS hours, MIN(created_at) AS first_at
               FROM training_records
               WHERE source='hr_import' AND import_batch_id LIKE ?
               GROUP BY import_batch_id""",
            ("B-%",),   # 字面 % 不能直接寫進 SQL：連線層會把 ? 換成 %s，psycopg2 會把 % 當佔位符
        ).fetchall()
        metas = conn.execute("SELECT * FROM import_batches").fetchall()
    meta_by_id = {m["batch_id"]: m for m in metas}
    agg_by_id = {a["batch_id"]: a for a in agg}
    out = []
    for batch_id in set(meta_by_id) | set(agg_by_id):
        m, a = meta_by_id.get(batch_id), agg_by_id.get(batch_id)
        count = int(a["n"]) if a else 0
        # 已登記但沒有任何紀錄、也不是已復原＝整批都被略過（例如全是重複），不必列出
        if m and m["status"] != "undone" and count == 0:
            continue
        try:
            resets = json.loads(m["base_resets"]) if m else []
        except ValueError:
            resets = []
        out.append({
            "batchId": batch_id,
            "createdAt": (m["created_at"] if m else "") or (a["first_at"] if a else "") or "",
            "operatorId": m["operator_id"] if m else "",
            "operatorName": m["operator_name"] if m else "",
            "fileName": m["file_name"] if m else "",
            "mode": m["mode"] if m else "",
            "status": m["status"] if m else "active",
            "count": count,
            "employees": int(a["emps"]) if a else 0,
            "hours": round(float(a["hours"]), 2) if a else 0,
            "baseResetCount": len(resets) if isinstance(resets, list) else 0,
            "undoneAt": (m["undone_at"] or "") if m else "",
            "undoneByName": m["undone_by_name"] if m else "",
            "undoneCount": int(m["undone_count"] or 0) if m else 0,
        })
    out.sort(key=lambda b: (b["createdAt"], b["batchId"]), reverse=True)
    return out


def undo_import_batch(batch_id: str, operator: dict) -> dict:
    """整批復原：刪除該批次仍為 hr_import 的紀錄、扣回員工累計核定時數、還原被歸零的
    歷史基數，批次改為 undone。匯入後被人工審核過、或已有附件的紀錄保留（回報 kept）。
    每個批次只能復原一次。整段在同一個交易內，任何一步失敗都不會留下半套狀態。"""
    batch_id = str(batch_id or "").strip()
    if not IMPORT_BATCH_RE.fullmatch(batch_id):
        raise ValueError("匯入批次編號不正確")
    now = now_iso()
    with edutrack_db.connect() as conn:
        meta = conn.execute("SELECT * FROM import_batches WHERE batch_id=? FOR UPDATE", (batch_id,)).fetchone()
        if meta and meta["status"] == "undone":
            raise ValueError("這個批次已經復原過了")
        rows = conn.execute(
            """SELECT r.record_id, r.employee_id, r.approved_hours, r.reviewer_id, r.created_at,
                      EXISTS (SELECT 1 FROM attachments a WHERE a.record_id = r.record_id) AS has_attachment
               FROM training_records r
               WHERE r.import_batch_id=? AND r.source='hr_import' FOR UPDATE""",
            (batch_id,),
        ).fetchall()
        if not rows and not meta:
            raise LookupError("查無此匯入批次")

        doomed, kept, minus, employees = [], 0, {}, set()
        hours = 0.0
        first_at = ""
        for r in rows:
            if (r["reviewer_id"] or "") or r["has_attachment"]:
                kept += 1
                continue
            doomed.append(r["record_id"])
            h = float(r["approved_hours"] or 0)
            if h > 0:
                minus[r["employee_id"]] = round(minus.get(r["employee_id"], 0.0) + h, 2)
            employees.add(r["employee_id"])
            hours = round(hours + h, 2)
            at = str(r["created_at"] or "")
            if at and (not first_at or at < first_at):
                first_at = at

        if doomed:
            conn.execute("DELETE FROM training_records WHERE record_id = ANY(?)", (doomed,))
        for employee_id, h in minus.items():
            conn.execute(
                "UPDATE employees SET total_approved=GREATEST(0,total_approved-?),updated_at=? WHERE employee_id=?",
                (h, now, employee_id),
            )

        restored = 0
        try:
            resets = json.loads(meta["base_resets"]) if meta else []
        except ValueError:
            resets = []
        for b in _clean_base_resets(resets):
            cur = conn.execute(
                "UPDATE employees SET history_base_hours=?,history_base_year=?,updated_at=? WHERE employee_id=?",
                (b["hours"], b["year"] or None, now, b["employeeId"]),
            )
            restored += cur.rowcount

        operator_name = operator.get("name") or operator["employeeId"]
        if meta:
            conn.execute(
                """UPDATE import_batches SET status='undone',undone_at=?,undone_by=?,undone_by_name=?,undone_count=?
                   WHERE batch_id=?""",
                (now, operator["employeeId"], operator_name, len(doomed), batch_id),
            )
        else:
            conn.execute(
                """INSERT INTO import_batches
                   (batch_id,created_at,operator_id,operator_name,file_name,mode,base_resets,status,
                    undone_at,undone_by,undone_by_name,undone_count)
                   VALUES (?,?,'','','','','[]','undone',?,?,?,?)""",
                (batch_id, first_at or now, now, operator["employeeId"], operator_name, len(doomed)),
            )
    return {"batchId": batch_id, "removed": len(doomed), "kept": kept,
            "employees": len(employees), "hours": hours, "restoredBases": restored}
