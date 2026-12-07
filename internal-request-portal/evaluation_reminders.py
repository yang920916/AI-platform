"""付費 AI 工具評估提醒：評估日前 7 天、逾期時提醒管理部（站內通知＋中央通知中心，不寄信）。

背景執行緒定期看一次（預設 15 分鐘）。每次評估的「即將到期」與「逾期」各提醒一次；評估改期後會依新日期再提醒。

- 站內通知先寫進本系統（ai_admin_notices），管理部的鈴鐺看得到。
- 中央通知送給所有 ``request:admin``。中央 IAM 連不上或名單取不到時，把原因記在那次評估上，下一輪再試；
  中央 IAM 依 ``external_ref`` 去重，所以重試不會變成重複通知。提醒失敗不影響任何案件操作。
- 通知只是提醒，不是唯一入口：管理清單會一直標示「待評估」「逾期未評估」。
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import date, timedelta

import ai_evaluations
import ai_tools
import app
import notification_client
import requester_names

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = max(60, int(os.getenv("AI_EVALUATION_REMINDER_INTERVAL_SECONDS", "900")))
STARTUP_DELAY_SECONDS = 15
CENTRAL_OFF = "中央通知未啟用，只發站內通知"

_stop = threading.Event()
_thread: threading.Thread | None = None
_run_lock = threading.Lock()


def _central_on() -> bool:
    return notification_client.ENABLED and bool(notification_client.CLIENT_SECRET)


def _pending(db, on: date) -> list[dict]:
    """還沒提醒過的評估：評估日前 7 天內是 due，過了評估日是 overdue（逾期時不再補送 due）。"""
    # 不再追蹤的案件（取消、沒交付帳號就結案、確認終止使用）在 reschedule 時已經把待辦評估取消，這裡只看待辦的
    rows = db.execute(
        "SELECT e.*, a.application_no, a.requested_plan, a.plan_tier, a.other_plan, a.applicant_name FROM ai_evaluations e "
        "JOIN ai_applications a ON a.id = e.application_id WHERE e.status = 'open' ORDER BY e.due_date, e.id"
    ).fetchall()
    pending = []
    for row in rows:
        due = date.fromisoformat(row["due_date"])
        if due < on and not row["overdue_sent_at"]:
            kind = "overdue"
        elif on <= due <= on + timedelta(days=ai_evaluations.REMIND_DAYS) and not row["reminder_sent_at"]:
            kind = "due"
        else:
            continue
        label = ai_evaluations.kind_label(row["kind"])
        plan = ai_tools.plan_label(row)
        if kind == "due":
            title = f"付費 AI 工具{label}即將到期"
            message = f"{row['application_no']}「{plan}」的{label}日期是 {row['due_date']}，請在期限前完成評估。"
        else:
            title = f"付費 AI 工具{label}已逾期"
            message = f"{row['application_no']}「{plan}」的{label}日期 {row['due_date']} 已過，尚未完成評估。"
        pending.append({"evaluation_id": row["id"], "application_id": row["application_id"], "kind": kind,
                        "due_date": row["due_date"], "title": title, "message": message})
    return pending


def run_once(on: date | None = None) -> dict:
    """提醒一次。回傳 {"notices": 新的站內通知數, "sent": 中央通知成功的評估數, "failed": 失敗的評估數}。"""
    on = on or ai_evaluations.today()
    with _run_lock:
        with app.connect() as db:
            pending = _pending(db, on)
            created = 0
            for item in pending:
                created += db.execute(
                    "INSERT OR IGNORE INTO ai_admin_notices (application_id, evaluation_id, kind, due_date, title, message, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (item["application_id"], item["evaluation_id"], item["kind"], item["due_date"], item["title"],
                     item["message"], ai_tools.now_iso()),
                ).rowcount
        if not pending:
            return {"notices": 0, "sent": 0, "failed": 0}
        # 網路動作放在交易外面，避免 IAM 慢的時候卡住資料庫
        results = {}
        admins = requester_names.admin_usernames() if _central_on() else []
        for item in pending:
            if not _central_on():
                results[item["evaluation_id"], item["kind"]] = ""
                continue
            if admins is None:
                results[item["evaluation_id"], item["kind"]] = "取不到管理部名單（中央 IAM 連不上），稍後再試"
                continue
            delivered = all([
                notification_client._send({
                    "username": username,
                    "external_ref": f"ai-evaluation-{item['kind']}:{item['evaluation_id']}:{item['due_date']}:{username}",
                    "category": f"ai_evaluation_{item['kind']}",
                    "title": item["title"],
                    "message": item["message"],
                    "target_path": f"/?ai={item['application_id']}",
                })
                for username in admins
            ])
            results[item["evaluation_id"], item["kind"]] = "" if delivered else "中央通知送不出去，稍後再試"
        timestamp = ai_tools.now_iso()
        with app.connect() as db:
            for (evaluation_id, kind), error in results.items():
                if error:
                    db.execute("UPDATE ai_evaluations SET reminder_error = ? WHERE id = ?", (error, evaluation_id))
                    continue
                note = "" if _central_on() else CENTRAL_OFF
                if kind == "overdue":
                    db.execute(
                        "UPDATE ai_evaluations SET overdue_sent_at = ?, reminder_sent_at = CASE WHEN reminder_sent_at = '' "
                        "THEN ? ELSE reminder_sent_at END, reminder_error = ? WHERE id = ?",
                        (timestamp, timestamp, note, evaluation_id),
                    )
                else:
                    db.execute("UPDATE ai_evaluations SET reminder_sent_at = ?, reminder_error = ? WHERE id = ?",
                               (timestamp, note, evaluation_id))
    failed = sum(1 for error in results.values() if error)
    return {"notices": created, "sent": len(results) - failed, "failed": failed}


def _loop() -> None:
    _stop.wait(STARTUP_DELAY_SECONDS)
    while not _stop.is_set():
        try:
            result = run_once()
            if result["notices"] or result["failed"]:
                logger.info("評估提醒：新的站內通知 %s 則、中央通知成功 %s、失敗 %s（失敗的下一輪再試）",
                            result["notices"], result["sent"], result["failed"])
        except Exception:  # noqa: BLE001 — 提醒失敗不能讓系統停掉
            logger.exception("評估提醒執行失敗，下一輪再試")
        _stop.wait(INTERVAL_SECONDS)


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="ai-evaluation-reminders", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
