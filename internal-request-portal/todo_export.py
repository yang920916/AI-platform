"""給管理部 TODO（todo-system）讀取的需求內容。

管理部把需求標成「待排程」或「已列入排程」後，todo-system 會用共用金鑰來這裡抓需求內容、往來回覆與附件，
在它的看板自動建立卡片。這裡只做「讀」，不改任何需求資料；沒有設定金鑰
（TODO_REQUEST_SYNC_KEY）時整個內部 API 不開放（HTTP 層回 404）。

只輸出看板卡片需要的欄位：不含提出人的帳號、信箱，也不含任何檔案路徑。
"""

from __future__ import annotations

import sqlite3

import requester_names

SCHEDULED = "已列入排程"
# 看板要自動建卡的狀態：還在排隊（待排程）與已經排上的（已列入排程）都要讓管理部在看板上看到。
SYNCED_STATUSES = ("待排程", SCHEDULED)

COMMON_FIELDS = (("department", "使用部門"), ("users", "使用對象"), ("user_count", "預計使用人數"))
PROTOTYPE_FIELDS = (
    ("project_status", "專案狀態"), ("technologies", "使用技術"), ("operation_guide", "操作方式"),
    ("completed_scope", "已完成內容"), ("support_needed", "希望協助"),
    ("prototype_url", "Prototype 網址"), ("github_url", "GitHub 儲存庫"),
)
IDEA_FIELDS = (
    ("current_process", "現在在做什麼"), ("problem_categories", "遇到的問題"), ("problem_detail", "問題補充說明"),
    ("frequency", "發生頻率"), ("input_sources", "輸入資料來源"), ("input_detail", "輸入資料說明"),
    ("process_flow", "處理流程"), ("expected_output", "預期成果與交付內容"), ("actual_case", "實際案例"),
)
MIN_KEY_LENGTH = 16


def usable_key(value: str) -> str:
    """共用金鑰太短，或還是 .env.example 的佔位字串（replace-with-…，全世界都看得到）時，一律當成沒設定
    （內部 API 不開放）：不能因為有人把範本原封不動複製成 .env，就讓需求內容對任何人敞開。"""
    value = (value or "").strip()
    return "" if len(value) < MIN_KEY_LENGTH or value.lower().startswith("replace-with") else value


# 一次最多回傳幾筆（已列入排程的需求本來就不多；上限只是防止意外的大量輸出）。
MAX_ITEMS = 500


def _attachments(db: sqlite3.Connection, request_id: int, message_id: int | None) -> list[dict]:
    if message_id is None:
        where, params = "request_id = ? AND message_id IS NULL", (request_id,)
    else:
        where, params = "request_id = ? AND message_id = ?", (request_id, message_id)
    return [
        {"id": row["id"], "name": row["original_name"], "size": row["size"], "createdAt": row["created_at"]}
        for row in db.execute(f"SELECT id, original_name, size, created_at FROM attachments WHERE {where} ORDER BY id", params)
    ]


def _scheduled_at(db: sqlite3.Connection, request_id: int) -> str | None:
    """最近一次標成「已列入排程」的時間（目前不是這個狀態就沒有）。"""
    row = db.execute(
        "SELECT created_at FROM submission_history WHERE request_id = ? AND detail LIKE ? ORDER BY id DESC LIMIT 1",
        (request_id, f"%→ {SCHEDULED}%"),
    ).fetchone()
    return row["created_at"] if row else None


def _export(db: sqlite3.Connection, row: sqlite3.Row) -> dict:
    item = requester_names.apply(dict(row))
    specific = PROTOTYPE_FIELDS if item["branch"] == "prototype" else IDEA_FIELDS
    fields = [
        {"label": label, "value": str(item[key]).strip()}
        for key, label in (*COMMON_FIELDS, *specific)
        if item.get(key) and str(item[key]).strip()
    ]
    request_id = item["id"]
    messages = [
        {
            "id": message["id"],
            "role": message["author_role"],
            "author": message["author_name"],
            "body": message["body"],
            "createdAt": message["created_at"],
            "attachments": _attachments(db, request_id, message["id"]),
        }
        for message in db.execute(
            "SELECT id, author_role, author_name, body, created_at FROM request_messages WHERE request_id = ? ORDER BY id",
            (request_id,),
        )
    ]
    return {
        "requestNo": item["request_no"],
        "requestId": request_id,
        "title": item["title"],
        "requester": item["requester"],
        "department": item["department"],
        "priority": item["priority"],
        "branch": item["branch"],
        "status": item["status"],
        "ownerUnit": item["owner_unit"] or "",
        "createdAt": item["created_at"],
        "scheduledAt": _scheduled_at(db, request_id) if item["status"] == SCHEDULED else None,
        "fields": fields,
        "messages": messages,
        "attachments": _attachments(db, request_id, None),
    }


def export_requests(db: sqlite3.Connection, include: list[str]) -> list[dict]:
    """所有「待排程」與「已列入排程」的需求，加上 include 指定的需求編號（狀態後來變了也要讓看板知道）。"""
    include = [str(no) for no in include[:MAX_ITEMS] if isinstance(no, str) and no.strip()]
    marks = ",".join("?" for _ in include)
    clause = f" OR request_no IN ({marks})" if include else ""
    rows = db.execute(
        f"SELECT * FROM submissions WHERE status IN ({','.join('?' for _ in SYNCED_STATUSES)}){clause} ORDER BY id LIMIT {MAX_ITEMS}",
        [*SYNCED_STATUSES, *include],
    ).fetchall()
    return [_export(db, row) for row in rows]


def find_attachment(db: sqlite3.Connection, attachment_id: int) -> sqlite3.Row | None:
    return db.execute(
        "SELECT attachments.original_name, attachments.stored_name, attachments.content_type, submissions.request_no "
        "FROM attachments JOIN submissions ON submissions.id = attachments.request_id WHERE attachments.id = ?",
        (attachment_id,),
    ).fetchone()
