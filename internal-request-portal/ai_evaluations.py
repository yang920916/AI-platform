"""付費 AI 工具申請 V1「AI審核評估」：席位指派、啟用與訂閱日期、試行與定期評估、排程與提醒資料。

排程規則（日曆天；落在休假日也不改日期）：

- 試行核准：用管理部審核時設定的「下次評估日期」。
- 長期：實際啟用日加 30 天首次評估；之後（含試行評估之後）以上一次評估完成日加 90 天。
- 短期：使用期間結束日評估一次；展延或轉長期後依新的期間與類型重新排。
- 評估結果選「延長觀察」：用管理部重新設定的日期。選「終止使用」：等管理部確認取消並解除全部人員後停止追蹤；
  決定不終止就照常排下一次。
- 追蹤範圍：核准後到結案前的案件，加上帳號已交付（有實際啟用日）的結案案件（V3：結案＝申請流程完成）。
- 續訂：有訂閱到期日時，到期前 30 天；已知的供應商取消期限更早，就用取消期限。
- 異常評估：管理部手動建立（長期未使用、需求終止、人員異動…）。
- 評估日前 7 天起列為「待評估」，過了評估日列為「逾期未評估」。

系統自動排定、改期或取消評估時都寫一筆「系統」的異動紀錄，案件明細看得到系統改了什麼。
席位增減先記成待處理；管理部確認實際採購或取消完成後，才改目前核定席位（不提前改帳）。
這裡的寫入函式和 ai_tools 一樣收 app.py 開好的 ``db``，回傳 ``(結果, 後續工作)``。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

import ai_tools
import requester_names
from auth import is_admin

EVALUATION_KINDS = (
    ("trial", "試行期滿評估"), ("first", "首次評估"), ("periodic", "定期評估"), ("short_end", "短期到期評估"),
    ("anomaly", "異常評估"), ("renewal", "續訂前評估"),
)
REGULAR_KINDS = {"trial", "first", "periodic", "short_end"}
ACTUAL_USAGES = (("normal", "正常使用"), ("low", "使用頻率偏低"), ("unused", "未使用"), ("no_data", "無法取得使用資料"))
YES_NO_UNSURE = (("yes", "是"), ("no", "否"), ("unsure", "尚不確定"))
EVALUATION_RESULTS = (
    ("keep", "維持現有席位"), ("increase", "增加席位"), ("decrease", "減少席位"), ("terminate", "終止使用"),
    ("extend", "延長觀察"),
)
ANOMALY_REASONS = (("unused", "長期未使用"), ("ended", "需求終止"), ("staffing", "人員異動"), ("other", "其他資源配置因素"))
SEAT_ACTIONS = (("pending", "待確認採購或取消"), ("done", "已完成調整"), ("dropped", "決定不調整"))
# 管理清單上的「需要處理」標記
ATTENTION = (
    ("due", "待評估"), ("overdue", "逾期未評估"), ("renewal", "即將續訂"), ("seat_action", "需要席位調整"),
    ("needs_data", "待補資料"), ("terminate", "建議終止使用"),
)
# 還要評估的案件：核准後、結案前的處理狀態，加上帳號已交付的結案案件（V3：結案＝申請流程完成，帳號照用）。
# 評估確認「終止使用」（service_ended_on）後就不再追蹤。
FLOW_STATUSES = ("approved", "purchasing", "allocating", "provisioning", "active", "expired")
REMIND_DAYS = 7
FIRST_DAYS = 30
PERIODIC_DAYS = 90
RENEWAL_DAYS = 30
RENEWAL_SOON_DAYS = 60
SYSTEM_ACTOR = "系統"
CALENDAR_PREFIX = "【AI 工具】"


def today() -> date:
    """今天（伺服器時區）。測試會替換這個函式。"""
    return date.today()


def options() -> dict:
    return {
        "evaluation_kinds": EVALUATION_KINDS, "actual_usages": ACTUAL_USAGES, "yes_no_unsure": YES_NO_UNSURE,
        "evaluation_results": EVALUATION_RESULTS, "anomaly_reasons": ANOMALY_REASONS, "seat_actions": SEAT_ACTIONS,
        "attention": ATTENTION,
        "evaluation_rules": {"remind_days": REMIND_DAYS, "first_days": FIRST_DAYS, "periodic_days": PERIODIC_DAYS,
                             "renewal_days": RENEWAL_DAYS},
    }


def init_schema(db: sqlite3.Connection) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS ai_seat_assignments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            name TEXT NOT NULL,
            department TEXT NOT NULL DEFAULT '',
            assigned_at TEXT NOT NULL,
            assigned_by_name TEXT NOT NULL,
            released_at TEXT NOT NULL DEFAULT '',
            released_by_name TEXT NOT NULL DEFAULT '',
            release_note TEXT NOT NULL DEFAULT '',
            FOREIGN KEY (application_id) REFERENCES ai_applications(id) ON DELETE CASCADE
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_seat_one_per_person
            ON ai_seat_assignments(application_id, username) WHERE released_at = '';
        CREATE TABLE IF NOT EXISTS ai_evaluations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            due_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'cancelled')),
            basis TEXT NOT NULL DEFAULT '',
            basis_key TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            reason_note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            created_by_name TEXT NOT NULL,
            completed_at TEXT NOT NULL DEFAULT '',
            evaluator_username TEXT NOT NULL DEFAULT '',
            evaluator_name TEXT NOT NULL DEFAULT '',
            actual_usage TEXT NOT NULL DEFAULT '',
            quota_shortage TEXT NOT NULL DEFAULT '',
            unmet_needs TEXT NOT NULL DEFAULT '',
            suggested_seats INTEGER,
            seats_before INTEGER,
            result TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            internal_note TEXT NOT NULL DEFAULT '',
            next_due_date TEXT NOT NULL DEFAULT '',
            seat_action TEXT NOT NULL DEFAULT '',
            seat_action_at TEXT NOT NULL DEFAULT '',
            seat_action_by_name TEXT NOT NULL DEFAULT '',
            seat_action_note TEXT NOT NULL DEFAULT '',
            cancel_reason TEXT NOT NULL DEFAULT '',
            reminder_sent_at TEXT NOT NULL DEFAULT '',
            overdue_sent_at TEXT NOT NULL DEFAULT '',
            reminder_error TEXT NOT NULL DEFAULT '',
            FOREIGN KEY (application_id) REFERENCES ai_applications(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_ai_evaluations_open ON ai_evaluations(status, due_date);
        CREATE INDEX IF NOT EXISTS idx_ai_evaluations_application ON ai_evaluations(application_id, id);
        CREATE TABLE IF NOT EXISTS ai_change_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            actor_username TEXT NOT NULL DEFAULT '',
            actor_name TEXT NOT NULL,
            summary TEXT NOT NULL,
            before_value TEXT NOT NULL DEFAULT '',
            after_value TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            admin_only INTEGER NOT NULL DEFAULT 0,
            auto INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (application_id) REFERENCES ai_applications(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_ai_change_log_application ON ai_change_log(application_id, id);
        CREATE TABLE IF NOT EXISTS ai_admin_notices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            evaluation_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            due_date TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (evaluation_id, kind, due_date),
            FOREIGN KEY (application_id) REFERENCES ai_applications(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS ai_admin_notice_reads (
            notice_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            read_at TEXT NOT NULL,
            PRIMARY KEY (notice_id, username),
            FOREIGN KEY (notice_id) REFERENCES ai_admin_notices(id) ON DELETE CASCADE
        );
        """
    )


# ── 共用 ─────────────────────────────────────────────────────────────


def kind_label(code: str) -> str:
    return ai_tools.label(EVALUATION_KINDS, code)


def _actor(user: dict | None) -> tuple[str, str]:
    if user is None:
        return "", SYSTEM_ACTOR
    return user["username"], user.get("name") or user["username"]


def log(db: sqlite3.Connection, application_id: int, kind: str, user: dict | None, summary: str, *, before: str = "",
        after: str = "", note: str = "", admin_only: bool = False, timestamp: str | None = None) -> None:
    """審核、席位、日期與評估的異動紀錄。user 是 None 代表系統自動做的。"""
    username, name = _actor(user)
    db.execute(
        "INSERT INTO ai_change_log (application_id, kind, actor_username, actor_name, summary, before_value, after_value, "
        "note, admin_only, auto, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (application_id, kind, username, name, summary, str(before), str(after), note, int(admin_only), int(user is None),
         timestamp or ai_tools.now_iso()),
    )


def _local_date(timestamp: str) -> date:
    return datetime.fromisoformat(timestamp).astimezone().date()


def _evaluations(db: sqlite3.Connection, application_id: int) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT * FROM ai_evaluations WHERE application_id = ? ORDER BY CASE WHEN completed_at = '' THEN 1 ELSE 0 END, completed_at, id",
        (application_id,),
    ).fetchall()


def _manageable(row: sqlite3.Row) -> bool:
    if row["decision"] not in ai_tools.APPROVE_RESULTS or row["service_ended_on"]:
        return False
    return row["status"] in FLOW_STATUSES or (row["status"] == "closed" and bool(row["activated_on"]))


def _can_assign(row: sqlite3.Row) -> bool:
    return _manageable(row) and row["status"] != "expired" and row["approved_seats"] is not None


def _admin_row(db: sqlite3.Connection, application_id: int, user: dict) -> sqlite3.Row | None:
    if not is_admin(user):
        raise PermissionError("只有管理部可以維護核定、席位與評估資料")
    return db.execute("SELECT * FROM ai_applications WHERE id = ?", (application_id,)).fetchone()


def _require_manageable(row: sqlite3.Row) -> None:
    if not _manageable(row):
        raise ValueError("只有核准後、尚未結案或取消的案件可以維護席位與評估資料")


def _touch(db: sqlite3.Connection, application_id: int, timestamp: str, **columns) -> None:
    columns = {**columns, "updated_at": timestamp}
    db.execute(f"UPDATE ai_applications SET {', '.join(f'{key} = ?' for key in columns)} WHERE id = ?",
               [*columns.values(), application_id])


def _active_assignments(db: sqlite3.Connection, application_id: int) -> int:
    return db.execute("SELECT COUNT(*) FROM ai_seat_assignments WHERE application_id = ? AND released_at = ''",
                      (application_id,)).fetchone()[0]


# ── 排程 ─────────────────────────────────────────────────────────────


def _regular_target(row: sqlite3.Row, evaluations: list[sqlite3.Row]):
    """試行／首次／定期／短期到期這條線上，下一次應該在哪天評估。回傳 (類型, 日期, 依據, key) 或 None。"""
    if not _manageable(row):
        return None
    done = [e for e in evaluations if e["status"] == "done" and e["kind"] in REGULAR_KINDS]
    last = done[-1] if done else None
    if last and last["result"] == "terminate" and last["seat_action"] != "dropped":
        return None  # 等管理部確認終止（確認後停止追蹤）；決定不終止就照常排下一次
    if last and last["result"] == "extend" and last["next_due_date"]:
        return last["kind"], last["next_due_date"], f"上次{kind_label(last['kind'])}選「延長觀察」，管理部重新設定的日期", ""
    if row["decision"] == "trial_approve" and row["trial_evaluation_date"] and not any(e["kind"] == "trial" for e in done):
        return ("trial", row["trial_evaluation_date"],
                f"試行核准設定的評估日期（試行期間 {row['trial_start']}～{row['trial_end']}）", "")
    if row["application_type"] == "long":
        if not done:
            if not row["activated_on"]:
                return None  # 沒有實際啟用日就不排首次評估，清單上標「待補資料」
            due = date.fromisoformat(row["activated_on"]) + timedelta(days=FIRST_DAYS)
            return "first", due.isoformat(), f"實際啟用日 {row['activated_on']} 加 {FIRST_DAYS} 天", ""
        completed = _local_date(last["completed_at"])
        due = completed + timedelta(days=PERIODIC_DAYS)
        return "periodic", due.isoformat(), f"上次評估完成日 {completed.isoformat()} 加 {PERIODIC_DAYS} 天", ""
    if any(e["kind"] == "short_end" for e in done):
        return None
    return "short_end", row["end_date"], f"短期使用期間結束日 {row['end_date']}", ""


def _renewal_target(row: sqlite3.Row, evaluations: list[sqlite3.Row]):
    if not _manageable(row) or not row["subscription_end"]:
        return None
    key = row["subscription_end"]
    done = [e for e in evaluations if e["status"] == "done" and e["kind"] == "renewal" and e["basis_key"] == key]
    if done:
        last = done[-1]
        if last["result"] == "extend" and last["next_due_date"]:
            return "renewal", last["next_due_date"], "上次續訂前評估選「延長觀察」，管理部重新設定的日期", key
        return None
    due = date.fromisoformat(key) - timedelta(days=RENEWAL_DAYS)
    basis = f"訂閱到期日 {key} 前 {RENEWAL_DAYS} 天"
    if row["cancel_deadline"] and row["cancel_deadline"] < due.isoformat():
        due, basis = date.fromisoformat(row["cancel_deadline"]), f"已知取消期限 {row['cancel_deadline']}（早於到期前 {RENEWAL_DAYS} 天）"
    return "renewal", due.isoformat(), basis, key


def _why_not(row: sqlite3.Row, evaluations: list[sqlite3.Row]) -> str:
    if row["service_ended_on"]:
        return f"已確認終止使用（{row['service_ended_on']}）"
    if row["status"] == "closed" and not row["activated_on"]:
        return "結案時沒有交付帳號"
    if row["status"] not in FLOW_STATUSES and row["status"] != "closed":
        return f"案件處理狀態為「{ai_tools.label(ai_tools.STATUSES, row['status'])}」"
    if row["decision"] not in ai_tools.APPROVE_RESULTS:
        return "目前審核結果不是核准類"
    done = [e for e in evaluations if e["status"] == "done" and e["kind"] in REGULAR_KINDS]
    if done and done[-1]["result"] == "terminate":
        return "上次評估建議終止使用，等管理部確認"
    return "排程條件已改變"


def _cancel(db: sqlite3.Connection, evaluation: sqlite3.Row, reason: str) -> str:
    db.execute("UPDATE ai_evaluations SET status = 'cancelled', cancel_reason = ? WHERE id = ?", (reason, evaluation["id"]))
    return f"系統取消{kind_label(evaluation['kind'])}（原訂 {evaluation['due_date']}）：{reason}"


def reschedule(db: sqlite3.Connection, application_id: int) -> list[str]:
    """依目前資料補上、改期或取消該有的評估；回傳系統做了哪些變更（同時寫進異動紀錄）。"""
    row = db.execute("SELECT * FROM ai_applications WHERE id = ?", (application_id,)).fetchone()
    if not row:
        return []
    evaluations = _evaluations(db, application_id)
    timestamp = ai_tools.now_iso()
    changes = []
    for kinds, target in ((REGULAR_KINDS, _regular_target(row, evaluations)), ({"renewal"}, _renewal_target(row, evaluations))):
        open_rows = [e for e in evaluations if e["status"] == "open" and e["kind"] in kinds]
        current = open_rows[0] if open_rows else None
        for extra in open_rows[1:]:
            changes.append(_cancel(db, extra, "同一時間只保留一次待辦評估"))
        if target is None:
            if current:
                changes.append(_cancel(db, current, _why_not(row, evaluations)))
            continue
        kind, due, basis, key = target
        if current is None:
            db.execute(
                "INSERT INTO ai_evaluations (application_id, kind, due_date, basis, basis_key, created_at, created_by_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (application_id, kind, due, basis, key, timestamp, SYSTEM_ACTOR),
            )
            changes.append(f"系統排定{kind_label(kind)}：{due}（{basis}）")
        elif (current["kind"], current["due_date"], current["basis_key"]) != (kind, due, key):
            db.execute(
                "UPDATE ai_evaluations SET kind = ?, due_date = ?, basis = ?, basis_key = ?, reminder_sent_at = '', "
                "overdue_sent_at = '', reminder_error = '' WHERE id = ?",
                (kind, due, basis, key, current["id"]),
            )
            changes.append(f"系統把{kind_label(current['kind'])}從 {current['due_date']} 改為{kind_label(kind)} {due}（{basis}）")
    if not _manageable(row):
        for evaluation in evaluations:
            if evaluation["status"] == "open" and evaluation["kind"] == "anomaly":
                changes.append(_cancel(db, evaluation, _why_not(row, evaluations)))
    for change in changes:
        log(db, application_id, "schedule", None, change, admin_only=True, timestamp=timestamp)
    return changes


def state_of(due_date: str, on: date | None = None) -> str:
    on = on or today()
    due = date.fromisoformat(due_date)
    if due < on:
        return "overdue"
    if due <= on + timedelta(days=REMIND_DAYS):
        return "due"
    return "scheduled"


# ── 清單與明細 ───────────────────────────────────────────────────────


def overview(db: sqlite3.Connection, application_ids: list[int] | None) -> dict[int, dict]:
    """管理清單每一筆的席位、下一次評估與「需要處理」標記。application_ids 是 None 時算全部案件。"""
    if application_ids is not None and not application_ids:
        return {}
    where, values = "", []
    if application_ids is not None:
        where, values = f"WHERE id IN ({','.join('?' for _ in application_ids)})", list(application_ids)
    rows = db.execute(f"SELECT * FROM ai_applications {where}", values).fetchall()
    ids = [row["id"] for row in rows]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    assigned = dict(db.execute(
        f"SELECT application_id, COUNT(*) FROM ai_seat_assignments WHERE released_at = '' AND application_id IN ({marks}) "
        "GROUP BY application_id", ids).fetchall())
    evaluations: dict[int, list[sqlite3.Row]] = {}
    for evaluation in db.execute(
        f"SELECT * FROM ai_evaluations WHERE application_id IN ({marks}) "
        "ORDER BY CASE WHEN completed_at = '' THEN 1 ELSE 0 END, completed_at, id", ids,
    ):
        evaluations.setdefault(evaluation["application_id"], []).append(evaluation)
    on = today()
    result = {}
    for row in rows:
        own = evaluations.get(row["id"], [])
        open_rows = sorted((e for e in own if e["status"] == "open"), key=lambda e: (e["due_date"], e["id"]))
        attention, needs = [], []
        states = {state_of(e["due_date"], on) for e in open_rows} if _manageable(row) else set()
        attention += [state for state in ("due", "overdue") if state in states]
        if _manageable(row):
            # 即將續訂：訂閱到期日或已知取消期限（取較早的）在 60 天內
            deadline = min(filter(None, (row["subscription_end"], row["cancel_deadline"])), default="")
            if deadline and 0 <= (date.fromisoformat(deadline) - on).days <= RENEWAL_SOON_DAYS:
                attention.append("renewal")
            pending = [e for e in own if e["seat_action"] == "pending"]
            if any(e["result"] != "terminate" for e in pending):
                attention.append("seat_action")
            if any(e["result"] == "terminate" for e in pending):
                attention.append("terminate")
            if row["status"] == "active" and row["application_type"] == "long" and not row["activated_on"]:
                needs.append("實際啟用日")
            if row["approved_seats"] is None:
                needs.append("核定席位數")
            if needs:
                attention.append("needs_data")
        upcoming = open_rows[0] if open_rows else None
        result[row["id"]] = {
            "assigned_count": assigned.get(row["id"], 0),
            "next_evaluation": {
                "id": upcoming["id"], "kind": upcoming["kind"], "kind_label": kind_label(upcoming["kind"]),
                "due_date": upcoming["due_date"], "state": state_of(upcoming["due_date"], on),
            } if upcoming else None,
            "attention": attention,
            "needs": needs,
        }
    return result


def _evaluation_view(evaluation: sqlite3.Row, admin: bool, on: date) -> dict:
    base = {
        "id": evaluation["id"], "kind": evaluation["kind"], "kind_label": kind_label(evaluation["kind"]),
        "status": evaluation["status"], "due_date": evaluation["due_date"], "completed_at": evaluation["completed_at"],
        "result": evaluation["result"], "result_label": ai_tools.label(EVALUATION_RESULTS, evaluation["result"]) if evaluation["result"] else "",
        "note": evaluation["note"], "suggested_seats": evaluation["suggested_seats"], "seats_before": evaluation["seats_before"],
        "seat_action": evaluation["seat_action"],
    }
    if not admin:
        return base
    return {
        **base, "basis": evaluation["basis"], "reason": evaluation["reason"], "reason_note": evaluation["reason_note"],
        "reason_label": ai_tools.label(ANOMALY_REASONS, evaluation["reason"]) if evaluation["reason"] else "",
        "created_by_name": evaluation["created_by_name"], "evaluator_name": evaluation["evaluator_name"],
        "actual_usage": evaluation["actual_usage"], "quota_shortage": evaluation["quota_shortage"],
        "unmet_needs": evaluation["unmet_needs"], "internal_note": evaluation["internal_note"],
        "next_due_date": evaluation["next_due_date"], "seat_action_note": evaluation["seat_action_note"],
        "seat_action_by_name": evaluation["seat_action_by_name"], "seat_action_at": evaluation["seat_action_at"],
        "cancel_reason": evaluation["cancel_reason"],
        "state": state_of(evaluation["due_date"], on) if evaluation["status"] == "open" else "",
        "reminder_sent_at": evaluation["reminder_sent_at"], "overdue_sent_at": evaluation["overdue_sent_at"],
        "reminder_error": evaluation["reminder_error"],
    }


def detail(db: sqlite3.Connection, row: sqlite3.Row, user: dict) -> dict:
    """案件明細要多帶的席位、評估與時間軸。申請人只看得到核定與評估結果、對外說明，看不到內部備註與授權名單。"""
    admin = is_admin(user)
    on = today()
    summary = overview(db, [row["id"]]).get(row["id"], {})
    evaluations = _evaluations(db, row["id"])
    if admin:
        shown = [_evaluation_view(e, True, on) for e in evaluations]
    else:
        shown = [_evaluation_view(e, False, on) for e in evaluations if e["status"] == "done"]
    timeline = [
        {"at": h["created_at"], "actor": h["operator_name"], "kind": "status", "auto": False,
         "title": f"處理狀態：{ai_tools.label(ai_tools.STATUSES, h['new_status'])}", "detail": h["comment"], "before": "", "after": ""}
        for h in db.execute("SELECT * FROM ai_application_history WHERE application_id = ?", (row["id"],))
    ]
    scope = "" if admin else " AND admin_only = 0"
    timeline += [
        {"at": c["created_at"], "actor": c["actor_name"], "kind": c["kind"], "auto": bool(c["auto"]),
         "title": c["summary"], "detail": c["note"], "before": c["before_value"], "after": c["after_value"]}
        for c in db.execute(f"SELECT * FROM ai_change_log WHERE application_id = ?{scope} ORDER BY id", (row["id"],))
    ]
    # 新的在前；同一秒寫入的（例如審核時同時改狀態與排程）讓後寫的排前面
    timeline.reverse()
    timeline.sort(key=lambda entry: entry["at"], reverse=True)
    data = {
        "assigned_count": summary.get("assigned_count", 0),
        "next_evaluation": summary.get("next_evaluation") if admin or _manageable(row) else None,
        "attention": summary.get("attention", []) if admin else [],
        "needs": summary.get("needs", []) if admin else [],
        "evaluations": shown,
        "timeline": timeline,
        "can_manage": admin and _manageable(row),
        "can_assign": admin and _can_assign(row),
        "can_set_seats": admin and _manageable(row) and row["approved_seats"] is None,
    }
    if admin:
        data["assignments"] = [dict(a) for a in db.execute(
            "SELECT id, username, name, department, assigned_at, assigned_by_name, released_at, released_by_name, release_note "
            "FROM ai_seat_assignments WHERE application_id = ? ORDER BY released_at != '', id", (row["id"],))]
    return data


# ── 管理部的寫入動作 ─────────────────────────────────────────────────


def _done(db: sqlite3.Connection, application_id: int, user: dict, changes: list[str] | None = None):
    item = ai_tools.get(db, application_id, user)
    item["auto_changes"] = changes or []
    return item, []


def assign_seat(db: sqlite3.Connection, application_id: int, payload: dict, user: dict):
    row = _admin_row(db, application_id, user)
    if not row:
        return None, []
    _require_manageable(row)
    if row["status"] == "expired":
        raise ValueError("已到期的案件不能再指派授權人員")
    if row["approved_seats"] is None:
        raise ValueError("這筆案件還沒有核定席位數，請先補填核定席位數再指派")
    username = ai_tools._text(payload, "username").lower()
    if not username:
        raise ValueError("請選擇要指派的同仁")
    people = requester_names.directory()
    if people is None:
        raise ValueError("暫時無法向中央 IAM 確認人員名單，請稍後再試")
    person = next((p for p in people if p["username"].lower() == username and p["active"]), None)
    if not person:
        raise ValueError("中央 IAM 找不到這位同仁，或帳號已停用")
    count = _active_assignments(db, application_id)
    if db.execute("SELECT 1 FROM ai_seat_assignments WHERE application_id = ? AND username = ? AND released_at = ''",
                  (application_id, username)).fetchone():
        raise ValueError(f"{person['name']} 已經指派在這筆申請；一位同仁只占一個席位")
    if count >= row["approved_seats"]:
        raise ValueError(f"已指派 {count} 人，已達核定席位數 {row['approved_seats']} 席；要再指派請先透過評估增加席位，或解除其他人員")
    timestamp = ai_tools.now_iso()
    db.execute(
        "INSERT INTO ai_seat_assignments (application_id, username, name, department, assigned_at, assigned_by_name) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (application_id, username, person["name"], person["department"], timestamp, _actor(user)[1]),
    )
    _touch(db, application_id, timestamp)
    log(db, application_id, "seat", user, f"指派授權人員：{person['name']}（{username}）",
        before=f"已指派 {count} 人", after=f"已指派 {count + 1} 人", admin_only=True, timestamp=timestamp)
    return _done(db, application_id, user)


def release_seat(db: sqlite3.Connection, application_id: int, assignment_id: int, payload: dict, user: dict):
    row = _admin_row(db, application_id, user)
    if not row:
        return None, []
    assignment = db.execute(
        "SELECT * FROM ai_seat_assignments WHERE id = ? AND application_id = ? AND released_at = ''",
        (assignment_id, application_id),
    ).fetchone()
    if not assignment:
        raise ValueError("這位授權人員已經解除，請重新整理")
    note = ai_tools._text(payload, "note")
    if len(note) > ai_tools.MESSAGE_LIMIT:
        raise ValueError(f"解除說明請在 {ai_tools.MESSAGE_LIMIT} 字以內")
    count = _active_assignments(db, application_id)
    timestamp = ai_tools.now_iso()
    db.execute("UPDATE ai_seat_assignments SET released_at = ?, released_by_name = ?, release_note = ? WHERE id = ?",
               (timestamp, _actor(user)[1], note, assignment_id))
    _touch(db, application_id, timestamp)
    log(db, application_id, "seat", user, f"解除授權人員：{assignment['name']}（{assignment['username']}）",
        before=f"已指派 {count} 人", after=f"已指派 {count - 1} 人", note=note, admin_only=True, timestamp=timestamp)
    return _done(db, application_id, user)


def update_service_dates(db: sqlite3.Connection, application_id: int, payload: dict, user: dict):
    """實際啟用日、訂閱到期日、已知取消期限。改了就重新排評估，並把系統的變更寫進紀錄。"""
    row = _admin_row(db, application_id, user)
    if not row:
        return None, []
    _require_manageable(row)
    names = {"activated_on": "實際啟用日", "subscription_end": "訂閱到期日", "cancel_deadline": "已知取消期限"}
    values = {key: ai_tools._date_field(payload, key, name, required=False) for key, name in names.items()}
    if row["activated_on"] and not values["activated_on"]:
        raise ValueError("實際啟用日已經填過，只能更正日期，不能清空")
    if values["activated_on"] and values["activated_on"] > today().isoformat():
        raise ValueError("實際啟用日不可晚於今天；帳號還沒開通前請先不要填")
    if values["cancel_deadline"] and not values["subscription_end"]:
        raise ValueError("填寫取消期限前，請先填寫訂閱到期日")
    if values["cancel_deadline"] and values["cancel_deadline"] > values["subscription_end"]:
        raise ValueError("取消期限不可晚於訂閱到期日")
    changed = {key: value for key, value in values.items() if value != row[key]}
    if not changed:
        raise ValueError("日期都沒有變更")
    timestamp = ai_tools.now_iso()
    _touch(db, application_id, timestamp, **changed)
    for key, value in changed.items():
        log(db, application_id, "service", user, f"{'更新' if row[key] else '填寫'}{names[key]}",
            before=row[key] or "未填", after=value or "清空", admin_only=key != "activated_on", timestamp=timestamp)
    return _done(db, application_id, user, reschedule(db, application_id))


def set_approved_seats(db: sqlite3.Connection, application_id: int, payload: dict, user: dict):
    """V1 以前核准的舊案件沒有核定席位數，由管理部補填一次（不從申請人數推算）。之後的增減走評估。"""
    row = _admin_row(db, application_id, user)
    if not row:
        return None, []
    _require_manageable(row)
    if row["approved_seats"] is not None:
        raise ValueError("這筆案件已有核定席位數；要增減請透過評估，確認採購或取消完成後再調整")
    try:
        seats = int(str(payload.get("approved_seats", "")).strip())
    except ValueError:
        raise ValueError("請填寫核定席位數（整數）") from None
    if not 1 <= seats <= int(row["expected_users"]):
        raise ValueError(f"核定席位數要在 1～{row['expected_users']}（申請人數）之間")
    note = ai_tools._text(payload, "note")
    if not note:
        raise ValueError("請在說明寫明這個席位數的依據（例如目前實際採購的數量）")
    timestamp = ai_tools.now_iso()
    _touch(db, application_id, timestamp, approved_seats=seats)
    log(db, application_id, "seats", user, f"補填核定席位數：{seats} 席（申請 {row['expected_users']} 人）",
        before="未核定", after=f"{seats} 席", note=note, timestamp=timestamp)
    return _done(db, application_id, user)


def adjust_period(db: sqlite3.Connection, application_id: int, payload: dict, user: dict):
    """短期展延或轉為長期（或其他期間調整）：改結束日與類型，並依新的規則重新排評估。"""
    row = _admin_row(db, application_id, user)
    if not row:
        return None, []
    _require_manageable(row)
    end_date = ai_tools._date_field(payload, "end_date", "使用期間結束日")
    application_type = ai_tools._text(payload, "application_type") or row["application_type"]
    ai_tools._check_choice(application_type, ai_tools.TYPES, "申請類型不正確")
    if end_date < row["start_date"]:
        raise ValueError("結束日不可早於使用期間開始日")
    note = ai_tools._text(payload, "note")
    if not note:
        raise ValueError("請寫明調整原因（例如展延或轉為長期使用）")
    if (end_date, application_type) == (row["end_date"], row["application_type"]):
        raise ValueError("使用期間與類型都沒有變更")
    timestamp = ai_tools.now_iso()
    _touch(db, application_id, timestamp, end_date=end_date, application_type=application_type)
    type_label = lambda code: ai_tools.label(ai_tools.TYPES, code)
    log(db, application_id, "period", user, "調整使用期間或類型",
        before=f"{row['start_date']}～{row['end_date']}，{type_label(row['application_type'])}",
        after=f"{row['start_date']}～{end_date}，{type_label(application_type)}", note=note, timestamp=timestamp)
    return _done(db, application_id, user, reschedule(db, application_id))


def create_anomaly(db: sqlite3.Connection, application_id: int, payload: dict, user: dict):
    row = _admin_row(db, application_id, user)
    if not row:
        return None, []
    _require_manageable(row)
    reason = ai_tools._text(payload, "reason")
    ai_tools._check_choice(reason, ANOMALY_REASONS, "請選擇異常評估的原因")
    due = ai_tools._date_field(payload, "due_date", "評估日期", required=False) or today().isoformat()
    if due < today().isoformat():
        raise ValueError("異常評估的日期不可早於今天")
    note = ai_tools._text(payload, "note")
    if reason == "other" and not note:
        raise ValueError("原因選「其他資源配置因素」時，請寫明說明")
    if len(note) > ai_tools.MESSAGE_LIMIT:
        raise ValueError(f"說明請在 {ai_tools.MESSAGE_LIMIT} 字以內")
    timestamp = ai_tools.now_iso()
    db.execute(
        "INSERT INTO ai_evaluations (application_id, kind, due_date, basis, reason, reason_note, created_at, created_by_name) "
        "VALUES (?, 'anomaly', ?, ?, ?, ?, ?, ?)",
        (application_id, due, f"管理部提前建立：{ai_tools.label(ANOMALY_REASONS, reason)}", reason, note, timestamp, _actor(user)[1]),
    )
    log(db, application_id, "evaluation", user, f"建立異常評估（{ai_tools.label(ANOMALY_REASONS, reason)}），評估日期 {due}",
        note=note, admin_only=True, timestamp=timestamp)
    return _done(db, application_id, user)


def _seat_count(payload: dict) -> int:
    try:
        seats = int(str(payload.get("suggested_seats", "")).strip())
    except ValueError:
        raise ValueError("請填寫建議後續席位數量（整數）") from None
    if seats < 0:
        raise ValueError("建議後續席位數量不可小於 0")
    return seats


def complete_evaluation(db: sqlite3.Connection, application_id: int, evaluation_id: int, payload: dict, user: dict):
    row = _admin_row(db, application_id, user)
    if not row:
        return None, []
    evaluation = db.execute("SELECT * FROM ai_evaluations WHERE id = ? AND application_id = ?",
                            (evaluation_id, application_id)).fetchone()
    if not evaluation or evaluation["status"] != "open":
        raise ValueError("這次評估已經完成或取消，請重新整理")
    _require_manageable(row)
    text = lambda key: ai_tools._text(payload, key)
    actual_usage, quota_shortage, unmet_needs, result = (text(key) for key in ("actual_usage", "quota_shortage", "unmet_needs", "result"))
    ai_tools._check_choice(actual_usage, ACTUAL_USAGES, "請選擇實際使用情形")
    ai_tools._check_choice(quota_shortage, YES_NO_UNSURE, "請選擇是否遇到額度或功能不足")
    ai_tools._check_choice(unmet_needs, YES_NO_UNSURE, "請選擇是否仍有未滿足的使用需求")
    ai_tools._check_choice(result, EVALUATION_RESULTS, "請選擇評估結果")
    current = row["approved_seats"]
    suggested = 0 if result == "terminate" else _seat_count(payload)
    if current is not None:
        if result in ("keep", "extend") and suggested != current:
            raise ValueError(f"選「{ai_tools.label(EVALUATION_RESULTS, result)}」時，建議席位數應等於目前核定的 {current} 席；要增減請選增加或減少席位")
        if result == "increase" and suggested <= current:
            raise ValueError(f"增加席位時，建議席位數要大於目前核定的 {current} 席")
        if result == "decrease" and not 1 <= suggested < current:
            raise ValueError(f"減少席位時，建議席位數要在 1～{current - 1} 之間；不再使用請選終止使用")
    elif result == "decrease" and suggested < 1:
        raise ValueError("減少席位時，建議席位數至少 1 席；不再使用請選終止使用")
    note, internal_note = text("note"), text("internal_note")
    if len(note) > ai_tools.MESSAGE_LIMIT or len(internal_note) > ai_tools.MESSAGE_LIMIT:
        raise ValueError(f"評估說明與內部備註請各在 {ai_tools.MESSAGE_LIMIT} 字以內")
    if actual_usage == "no_data" and not note:
        raise ValueError("選「無法取得使用資料」時，請在評估說明寫明判斷依據與後續處理方式")
    if result != "keep" and not note:
        raise ValueError("請在評估說明寫明調整原因及後續處理方式")
    next_due = ""
    if result == "extend":
        next_due = ai_tools._date_field(payload, "next_due_date", "延長觀察後的下次評估日期")
        if next_due <= today().isoformat():
            raise ValueError("延長觀察後的下次評估日期要晚於今天")
    timestamp = ai_tools.now_iso()
    username, name = _actor(user)
    db.execute(
        "UPDATE ai_evaluations SET status = 'done', completed_at = ?, evaluator_username = ?, evaluator_name = ?, actual_usage = ?, "
        "quota_shortage = ?, unmet_needs = ?, suggested_seats = ?, seats_before = ?, result = ?, note = ?, internal_note = ?, "
        "next_due_date = ?, seat_action = ? WHERE id = ?",
        (timestamp, username, name, actual_usage, quota_shortage, unmet_needs, suggested, current, result, note, internal_note,
         next_due, "pending" if result in ("increase", "decrease", "terminate") else "", evaluation_id),
    )
    result_label = ai_tools.label(EVALUATION_RESULTS, result)
    seats_text = f"，建議席位 {current if current is not None else '未核定'} → {suggested}" if result in ("increase", "decrease") else ""
    log(db, application_id, "evaluation", user, f"完成{kind_label(evaluation['kind'])}：{result_label}{seats_text}",
        before="" if current is None else f"{current} 席", after=f"{suggested} 席", note=note, timestamp=timestamp)
    if evaluation["kind"] == "anomaly" and result == "extend":
        db.execute(
            "INSERT INTO ai_evaluations (application_id, kind, due_date, basis, reason, reason_note, created_at, created_by_name) "
            "VALUES (?, 'anomaly', ?, '上次異常評估選「延長觀察」，管理部重新設定的日期', ?, ?, ?, ?)",
            (application_id, next_due, evaluation["reason"], evaluation["reason_note"], timestamp, name),
        )
    _touch(db, application_id, timestamp)
    return _done(db, application_id, user, reschedule(db, application_id))


def confirm_seat_change(db: sqlite3.Connection, application_id: int, evaluation_id: int, payload: dict, user: dict):
    """評估建議增減席位或終止使用後，管理部確認實際採購或取消完成（才改核定席位），或決定不調整。

    終止使用確認後：核定席位改為 0、記下停止使用日期，之後不再排評估（V3）。"""
    row = _admin_row(db, application_id, user)
    if not row:
        return None, []
    evaluation = db.execute(
        "SELECT * FROM ai_evaluations WHERE id = ? AND application_id = ? AND seat_action = 'pending'",
        (evaluation_id, application_id),
    ).fetchone()
    if not evaluation:
        raise ValueError("這項席位調整已經處理過，請重新整理")
    action, note = ai_tools._text(payload, "action"), ai_tools._text(payload, "note")
    if action not in ("done", "dropped"):
        raise ValueError("請選擇已完成調整或決定不調整")
    if action == "dropped" and not note:
        raise ValueError("決定不調整時，請寫明原因")
    timestamp = ai_tools.now_iso()
    before, after = row["approved_seats"], evaluation["suggested_seats"]
    terminate = evaluation["result"] == "terminate"
    if action == "done":
        assigned = _active_assignments(db, application_id)
        if terminate and assigned:
            raise ValueError(f"目前還有 {assigned} 位授權人員；確認終止使用前，請先解除所有授權人員")
        if after < assigned:
            raise ValueError(f"目前已指派 {assigned} 人，多於調整後的 {after} 席；請先解除多出的授權人員再確認")
        reason = "；".join(part for part in (evaluation["note"], note) if part)
        if terminate:
            _touch(db, application_id, timestamp, approved_seats=0, service_ended_on=today().isoformat())
            log(db, application_id, "seats", user, "確認終止使用：已取消，不再排定評估",
                before="未核定" if before is None else f"{before} 席", after="0 席", note=reason, timestamp=timestamp)
        else:
            _touch(db, application_id, timestamp, approved_seats=after)
            log(db, application_id, "seats", user, f"席位調整完成：核定席位 {before if before is not None else '未核定'} → {after} 席",
                before="未核定" if before is None else f"{before} 席", after=f"{after} 席", note=reason, timestamp=timestamp)
    elif terminate:
        _touch(db, application_id, timestamp)
        log(db, application_id, "seats", user, "評估建議終止使用，決定繼續使用", note=note, timestamp=timestamp)
    else:
        _touch(db, application_id, timestamp)
        log(db, application_id, "seats", user, f"評估建議的席位調整（{after} 席）決定不執行", note=note, timestamp=timestamp)
    db.execute(
        "UPDATE ai_evaluations SET seat_action = ?, seat_action_at = ?, seat_action_by_name = ?, seat_action_note = ? WHERE id = ?",
        (action, timestamp, _actor(user)[1], note, evaluation_id),
    )
    return _done(db, application_id, user, reschedule(db, application_id))


# ── 管理部的站內通知（評估提醒）─────────────────────────────────────


def admin_notices(db: sqlite3.Connection, user: dict) -> list[dict]:
    if not is_admin(user):
        return []
    return [
        {**dict(row), "is_read": bool(row["is_read"])}
        for row in db.execute(
            "SELECT n.id, n.application_id, n.title, n.message, n.created_at, a.application_no, "
            "EXISTS (SELECT 1 FROM ai_admin_notice_reads r WHERE r.notice_id = n.id AND r.username = ?) AS is_read "
            "FROM ai_admin_notices n JOIN ai_applications a ON a.id = n.application_id "
            "ORDER BY n.created_at DESC, n.id DESC LIMIT 200",
            (user["username"].lower(),),
        )
    ]


def mark_admin_notice_read(db: sqlite3.Connection, notice_id: int, user: dict) -> bool:
    if not is_admin(user) or not db.execute("SELECT 1 FROM ai_admin_notices WHERE id = ?", (notice_id,)).fetchone():
        return False
    db.execute("INSERT OR IGNORE INTO ai_admin_notice_reads (notice_id, username, read_at) VALUES (?, ?, ?)",
               (notice_id, user["username"].lower(), ai_tools.now_iso()))
    return True


# ── 給行程總覽（管理部）的日期 ───────────────────────────────────────


def calendar_entries(db: sqlite3.Connection, on: date | None = None) -> list[dict]:
    """評估日期、訂閱到期日與取消期限；只同步給管理部。username 由呼叫端依管理部名單展開。"""
    on = on or today()
    entries = []
    for row in db.execute(
        "SELECT e.id, e.kind, e.due_date, a.id AS application_id, a.application_no FROM ai_evaluations e "
        "JOIN ai_applications a ON a.id = e.application_id WHERE e.status = 'open' ORDER BY e.id"
    ):
        entries.append({"ref": f"ai-eval-{row['id']}", "date": row["due_date"], "done": False,
                        "title": f"{CALENDAR_PREFIX}{row['application_no']} {kind_label(row['kind'])}",
                        "path": f"/?ai={row['application_id']}"})
    for row in db.execute("SELECT * FROM ai_applications WHERE subscription_end != '' ORDER BY id"):
        if not _manageable(row):
            continue
        for column, name in (("subscription_end", "訂閱到期"), ("cancel_deadline", "供應商取消期限")):
            if row[column]:
                entries.append({"ref": f"ai-{column}-{row['id']}-{row[column]}", "date": row[column],
                                "done": date.fromisoformat(row[column]) < on,
                                "title": f"{CALENDAR_PREFIX}{row['application_no']} {name}", "path": f"/?ai={row['id']}"})
    return entries
