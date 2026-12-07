from __future__ import annotations

import hmac
import json
import html
import logging
import mimetypes
import os
import re
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from email.parser import BytesParser
from email.policy import default
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import ai_evaluations
import ai_tools
import notification_client
import pdf_export
import replies
import requester_names
import todo_export

logging.basicConfig(
    level=getattr(logging, os.environ.get("REQUEST_SYSTEM_LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

from auth import (
    AuthenticationError,
    SESSION_COOKIE_NAME,
    STATE_COOKIE_NAME,
    current_user,
    delete_cookie_header,
    finish_login,
    iam_public_origin,
    is_admin,
    logout_url,
    start_login,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DB_PATH = Path(os.environ.get("REQUEST_SYSTEM_DB", BASE_DIR / "data" / "requests.db"))
UPLOAD_DIR = Path(os.environ.get("REQUEST_SYSTEM_UPLOADS", BASE_DIR / "uploads"))
HOST = os.environ.get("REQUEST_SYSTEM_HOST", "127.0.0.1")
PORT = int(os.environ.get("REQUEST_SYSTEM_PORT", "8004"))
MAX_BODY_BYTES = max(1, int(os.environ.get("REQUEST_SYSTEM_MAX_BODY_MB", "50"))) * 1024 * 1024
# 管理部 TODO（todo-system）讀取「已列入排程」需求用的共用金鑰。沒設定就不開放內部 API（回 404）。
TODO_SYNC_KEY = todo_export.usable_key(os.environ.get("TODO_REQUEST_SYNC_KEY", ""))
if os.environ.get("TODO_REQUEST_SYNC_KEY", "").strip() and not TODO_SYNC_KEY:
    logging.warning("TODO_REQUEST_SYNC_KEY 太短或還是範本的佔位字串，管理部 TODO 的內部 API 維持關閉")

# 瀏覽器可直接顯示、且不會在本系統網域執行腳本的附件類型。Content-Type 一律由副檔名決定，
# 不採用上傳者提供的值；.html / .svg 這類檔案不在清單內，只能下載。
INLINE_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".txt": "text/plain; charset=utf-8", ".csv": "text/plain; charset=utf-8", ".log": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8", ".json": "text/plain; charset=utf-8",
}
INLINE_TEXT_LIMIT = 5 * 1024 * 1024

STATUSES = ("已送出", "待補資料", "評估中", "待確認主責單位", "待排程", "已列入排程", "暫緩 / 不執行")
PRIORITIES = ("低", "中", "高", "緊急")
BRANCHES = ("prototype", "idea")
# process_flow 已不在表單收集，保留欄位只為了讓舊需求單的內容仍能顯示
FIELDS = (
    "title", "requester", "department", "priority", "branch", "users", "user_count",
    "project_status", "technologies", "prototype_url", "github_url", "operation_guide",
    "completed_scope", "support_needed", "current_process", "problem_categories", "problem_detail",
    "frequency", "input_sources", "input_detail", "process_flow", "expected_output", "actual_case",
)


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_no TEXT UNIQUE,
                title TEXT NOT NULL,
                requester TEXT NOT NULL,
                requester_username TEXT NOT NULL DEFAULT '',
                department TEXT NOT NULL,
                priority TEXT NOT NULL DEFAULT '中',
                branch TEXT NOT NULL,
                users TEXT NOT NULL,
                user_count TEXT,
                project_status TEXT,
                technologies TEXT,
                prototype_url TEXT,
                github_url TEXT,
                operation_guide TEXT,
                completed_scope TEXT,
                support_needed TEXT,
                current_process TEXT,
                problem_categories TEXT,
                problem_detail TEXT,
                frequency TEXT,
                input_sources TEXT,
                input_detail TEXT,
                process_flow TEXT,
                expected_output TEXT,
                actual_case TEXT,
                completeness TEXT NOT NULL DEFAULT '完整',
                status TEXT NOT NULL DEFAULT '已送出',
                supplement_note TEXT,
                owner_unit TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id INTEGER NOT NULL,
                original_name TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                content_type TEXT,
                size INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (request_id) REFERENCES submissions(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS submission_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (request_id) REFERENCES submissions(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (request_id) REFERENCES submissions(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS supplement_responses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id INTEGER NOT NULL,
                response TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (request_id) REFERENCES submissions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_submissions_status_updated ON submissions(status, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_submissions_branch_updated ON submissions(branch, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_notifications_read_created ON notifications(is_read, created_at DESC);
            """
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(submissions)")}
        if "requester_username" not in columns:
            db.execute("ALTER TABLE submissions ADD COLUMN requester_username TEXT NOT NULL DEFAULT ''")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_submissions_requester_updated "
            "ON submissions(requester_username, updated_at DESC)"
        )
        replies.init_schema(db)
        ai_tools.init_schema(db)
        db.execute("PRAGMA optimize")


def clean(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def validate(payload: dict, partial: bool = False) -> dict:
    data = {key: clean(value) for key, value in payload.items() if key in FIELDS or key in ("status", "supplement_note", "supplement_response", "owner_unit")}
    if not partial:
        required = ["title", "requester", "department", "branch", "users"]
        if data.get("branch") == "prototype":
            required += ["project_status", "completed_scope", "support_needed"]
        elif data.get("branch") == "idea":
            required += ["problem_categories", "frequency", "expected_output", "actual_case"]
        missing = [field for field in required if not data.get(field)]
        if missing:
            raise ValueError("請完成所有必填欄位")
        if data.get("branch") == "idea" and "其他" in data.get("problem_categories", "") and not data.get("problem_detail"):
            raise ValueError("選擇「其他」問題時，請填寫問題補充說明")
    if "branch" in data and data["branch"] not in BRANCHES:
        raise ValueError("提報類型不正確")
    if "priority" in data and data["priority"] not in PRIORITIES:
        raise ValueError("緊急程度不正確")
    if "status" in data and data["status"] not in STATUSES:
        raise ValueError("狀態不正確")
    limits = {"title": 120, "requester": 50, "department": 60, "users": 200, "github_url": 500, "prototype_url": 500}
    for field, limit in limits.items():
        if field in data and len(data[field]) > limit:
            raise ValueError(f"{field} 超過 {limit} 字")
    for field in ("github_url", "prototype_url"):
        if data.get(field):
            parsed = urlparse(data[field])
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"{field} 必須是有效的 http 或 https 網址")
    if not partial:
        data.setdefault("priority", "中")
    return data


def calculate_completeness(data: dict, file_count: int = 0) -> str:
    if data.get("branch") == "prototype":
        useful = data.get("prototype_url") or data.get("github_url") or file_count
        return "完整" if useful and data.get("operation_guide") else "待補附件/操作方式"
    useful = data.get("input_sources") or file_count
    return "完整" if useful and data.get("actual_case") else "待補範例資料"


def save_attachments(db: sqlite3.Connection, request_id: int, request_no: str, parts: list[dict], message_id: int | None = None) -> None:
    folder = UPLOAD_DIR / request_no
    folder.mkdir(parents=True, exist_ok=True)
    timestamp = now_iso()
    for part in parts:
        original = Path(part["filename"]).name[:240]
        suffix = Path(original).suffix[:20]
        stored = f"{uuid.uuid4().hex}{suffix}"
        target = folder / stored
        target.write_bytes(part["content"])
        db.execute(
            "INSERT INTO attachments (request_id, message_id, original_name, stored_name, content_type, size, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (request_id, message_id, original, stored, part.get("content_type", "application/octet-stream"), len(part["content"]), timestamp),
        )


def create_submission(payload: dict, attachments: list[dict], user: dict) -> dict:
    payload = {
        **payload,
        "requester": user.get("name") or user["username"],
        "department": user.get("department") or payload.get("department", ""),
    }
    data = validate(payload)
    timestamp = now_iso()
    with connect() as db:
        columns = [*FIELDS, "requester_username"]
        values = [data.get(field, "") for field in FIELDS] + [user["username"]]
        cursor = db.execute(
            f"INSERT INTO submissions ({','.join(columns)}, completeness, status, created_at, updated_at) VALUES ({','.join('?' for _ in columns)}, ?, '已送出', ?, ?)",
            [*values, calculate_completeness(data, len(attachments)), timestamp, timestamp],
        )
        request_id = cursor.lastrowid
        request_no = f"REQ-{datetime.now().year}-{request_id:04d}"
        db.execute("UPDATE submissions SET request_no = ? WHERE id = ?", (request_no, request_id))
        save_attachments(db, request_id, request_no, attachments)
        db.execute("INSERT INTO submission_history (request_id, action, detail, created_at) VALUES (?, 'created', '需求已送出，等待管理部初步確認', ?)", (request_id, timestamp))
    item = get_submission(request_id, user)
    notification_client.dispatch(notification_client.notify_request_created, item, user["username"])
    return item


def inline_content_type(filename: str) -> str | None:
    return INLINE_TYPES.get(Path(filename).suffix.lower())


def inline_text_body(target: Path) -> bytes | None:
    """純文字附件統一轉成 UTF-8 顯示；台灣 Excel 另存的 CSV 常是 Big5，直接當 UTF-8 送會變亂碼。"""
    if target.stat().st_size > INLINE_TEXT_LIMIT:
        return None
    raw = target.read_bytes()
    for encoding in ("utf-8-sig", "cp950"):
        try:
            return raw.decode(encoding).encode("utf-8")
        except UnicodeDecodeError:
            continue
    return None


def attachment_rows(db: sqlite3.Connection, request_id: int, message_id: int | None = None) -> list[dict]:
    """Attachments of the request itself, or (with message_id) of one reply in the conversation."""
    if message_id is None:
        where, params = "request_id = ? AND message_id IS NULL", (request_id,)
    else:
        where, params = "request_id = ? AND message_id = ?", (request_id, message_id)
    rows = db.execute(f"SELECT id, original_name, content_type, size, created_at FROM attachments WHERE {where} ORDER BY id", params)
    return [{**dict(row), "previewable": inline_content_type(row["original_name"]) is not None} for row in rows]


def _scope_sql(user: dict, column: str = "requester_username") -> tuple[str, list[str]]:
    if is_admin(user):
        return "", []
    return f" AND {column} = ?", [user["username"]]


def get_submission(request_id: int, user: dict) -> dict | None:
    scope_sql, scope_values = _scope_sql(user)
    with connect() as db:
        row = db.execute(
            f"SELECT * FROM submissions WHERE id = ?{scope_sql}",
            [request_id, *scope_values],
        ).fetchone()
        if not row:
            return None
        result = requester_names.apply(dict(row))
        result["attachments"] = attachment_rows(db, request_id)
        result["messages"] = [{**m, "attachments": attachment_rows(db, request_id, m["id"])} for m in replies.list_messages(db, request_id)]
        result["can_reply"] = not is_admin(user) and replies.requester_can_reply(db, row)
        result["history"] = [dict(item) for item in db.execute("SELECT detail, created_at FROM submission_history WHERE request_id = ? ORDER BY id DESC", (request_id,))]
        result["supplement_responses"] = [dict(item) for item in db.execute("SELECT response, created_at FROM supplement_responses WHERE request_id = ? ORDER BY id DESC", (request_id,))]
        return result


def list_submissions(params: dict[str, list[str]], user: dict) -> list[dict]:
    clauses, values = [], []
    search = clean(params.get("search", [""])[0])
    status = clean(params.get("status", [""])[0])
    branch = clean(params.get("branch", [""])[0])
    if search:
        matched = requester_names.usernames_matching(search)
        by_legal_name = f" OR requester_username IN ({','.join('?' for _ in matched)})" if matched else ""
        clauses.append(f"(request_no LIKE ? OR title LIKE ? OR requester LIKE ? OR department LIKE ?{by_legal_name})")
        values.extend([f"%{search}%"] * 4 + matched)
    if status in STATUSES:
        clauses.append("status = ?"); values.append(status)
    if branch in BRANCHES:
        clauses.append("branch = ?"); values.append(branch)
    if not is_admin(user):
        clauses.append("requester_username = ?"); values.append(user["username"])
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    with connect() as db:
        rows = db.execute(f"SELECT * FROM submissions {where} ORDER BY updated_at DESC, id DESC", values).fetchall()
        items = []
        for row in rows:
            item = requester_names.apply(dict(row))
            item["attachment_count"] = db.execute("SELECT COUNT(*) FROM attachments WHERE request_id = ?", (row["id"],)).fetchone()[0]
            items.append(item)
        return items


def _author(user: dict) -> tuple[str, str]:
    """(role, display name) stored with a message."""
    if is_admin(user):
        return "admin", replies.ADMIN_AUTHOR
    return "user", user.get("name") or user["username"]


def add_reply(request_id: int, payload: dict, attachments: list[dict], user: dict) -> dict | None:
    """The requester answers 管理部 (text and/or files) without changing the request's status."""
    if is_admin(user):
        raise PermissionError("管理部請在「管理部處理」區塊回覆提報人")
    body = clean(payload.get("body"))
    if not body and not attachments:
        raise ValueError("請輸入回覆內容，或附上檔案")
    if len(body) > replies.BODY_LIMIT:
        raise ValueError(f"回覆內容請在 {replies.BODY_LIMIT} 字以內")
    with connect() as db:
        current = db.execute(
            "SELECT * FROM submissions WHERE id = ? AND requester_username = ?", (request_id, user["username"])
        ).fetchone()
        if not current:
            return None
        if not replies.requester_can_reply(db, current):
            raise PermissionError("管理部回覆後才能再回覆這筆需求")
        timestamp = now_iso()
        message_id = replies.add_message(db, request_id, *_author(user), body, timestamp)
        save_attachments(db, request_id, current["request_no"], attachments, message_id)
        detail = "提報人已回覆" + (f"，附 {len(attachments)} 個檔案" if attachments else "")
        db.execute("INSERT INTO submission_history (request_id, action, detail, created_at) VALUES (?, 'replied', ?, ?)", (request_id, detail, timestamp))
        db.execute("UPDATE submissions SET updated_at = ? WHERE id = ?", (timestamp, request_id))
    item = get_submission(request_id, user)
    notification_client.dispatch(notification_client.notify_requester_replied, item, user["username"], message_id, body, len(attachments))
    return item


def update_submission(request_id: int, payload: dict, user: dict, attachments: list[dict] | None = None) -> dict | None:
    if not is_admin(user):
        allowed = {"status", "supplement_response", "supplement_note"}
        if set(payload) - allowed or payload.get("status") != "已送出" or clean(payload.get("supplement_note")):
            raise PermissionError("一般使用者只能回覆自己的補件需求")
    data = validate(payload, partial=True)
    supplement_response = data.pop("supplement_response", "")
    attachments = attachments or []
    scope_sql, scope_values = _scope_sql(user)
    with connect() as db:
        current = db.execute(
            f"SELECT * FROM submissions WHERE id = ?{scope_sql}",
            [request_id, *scope_values],
        ).fetchone()
        if not current:
            return None
        if not is_admin(user) and current["status"] != "待補資料":
            raise PermissionError("這筆需求目前不在待補資料狀態")
        status = data.get("status", current["status"])
        new_note = data.get("supplement_note")
        reply_changed = is_admin(user) and bool(new_note) and new_note != clean(current["supplement_note"])
        reply = new_note if reply_changed else ""
        if current["status"] == "待補資料" and status == "已送出" and not supplement_response:
            raise ValueError("請填寫補件說明或問題回覆")
        timestamp = now_iso()
        if data:
            db.execute(f"UPDATE submissions SET {','.join(f'{key}=?' for key in data)}, updated_at=? WHERE id=?", [*data.values(), timestamp, request_id])
        detail = "需求內容已更新"
        message_id = None
        if status == "待補資料":
            if reply_changed or current["status"] != "待補資料":
                note = data.get("supplement_note") or "請補充需求相關資料"
                detail = "管理部退回補件"
                db.execute("INSERT INTO notifications (request_id, title, message, created_at) VALUES (?, '需求待補資料', ?, ?)", (request_id, f"{current['request_no']}｜{note}", timestamp))
                message_id = replies.add_message(db, request_id, "admin", replies.ADMIN_AUTHOR, note, timestamp)
        elif current["status"] == "待補資料" and status == "已送出":
            detail = "提報人已完成補件並重新送出"
            db.execute(
                "INSERT INTO supplement_responses (request_id, response, created_at) VALUES (?, ?, ?)",
                (request_id, supplement_response, timestamp),
            )
            message_id = replies.add_message(db, request_id, *_author(user), supplement_response, timestamp)
        elif "status" in data and status != current["status"]:
            detail = f"狀態更新：{current['status']} → {status}" + ("，並回覆提報人" if reply else "")
        elif reply:
            detail = "管理部已回覆提報人"
        if reply and message_id is None:
            message_id = replies.add_message(db, request_id, "admin", replies.ADMIN_AUTHOR, reply, timestamp)
        save_attachments(db, request_id, current["request_no"], attachments, message_id)
        if "status" in data and status != current["status"] and status != "待補資料":
            message = f"{current['request_no']}｜{current['status']} → {status}" + (f"｜{reply}" if reply else "")
            db.execute(
                "INSERT INTO notifications (request_id, title, message, created_at) VALUES (?, '需求狀態已更新', ?, ?)",
                (request_id, message, timestamp),
            )
        elif reply and status != "待補資料":
            db.execute(
                "INSERT INTO notifications (request_id, title, message, created_at) VALUES (?, '管理部已回覆', ?, ?)",
                (request_id, f"{current['request_no']}｜{reply}", timestamp),
            )
        db.execute("INSERT INTO submission_history (request_id, action, detail, created_at) VALUES (?, 'updated', ?, ?)", (request_id, detail, timestamp))
        count = db.execute("SELECT COUNT(*) FROM attachments WHERE request_id = ?", (request_id,)).fetchone()[0]
        merged = dict(current); merged.update(data)
        db.execute("UPDATE submissions SET completeness=? WHERE id=?", (calculate_completeness(merged, count), request_id))
    item = get_submission(request_id, user)
    status_changed = status != current["status"]
    if status_changed and not is_admin(user) and current["status"] == "待補資料" and status == "已送出":
        notification_client.dispatch(
            notification_client.notify_supplement_completed,
            item,
            user["username"],
            timestamp,
        )
    elif is_admin(user) and (status_changed or reply_changed):
        notification_client.dispatch(
            notification_client.notify_status_changed,
            item,
            current["status"],
            timestamp,
            reply,
        )
    return item


def get_stats(user: dict) -> dict:
    scope_sql, scope_values = _scope_sql(user)
    where = f"WHERE 1=1{scope_sql}"
    with connect() as db:
        total = db.execute(f"SELECT COUNT(*) FROM submissions {where}", scope_values).fetchone()[0]
        grouped = {
            row["status"]: row["count"]
            for row in db.execute(
                f"SELECT status, COUNT(*) count FROM submissions {where} GROUP BY status",
                scope_values,
            )
        }
        unread = db.execute(
            "SELECT COUNT(*) FROM notifications "
            "JOIN submissions ON submissions.id=notifications.request_id "
            "WHERE notifications.is_read=0 AND submissions.requester_username=?",
            (user["username"],),
        ).fetchone()[0]
    return {"total": total, "submitted": grouped.get("已送出", 0), "supplement": grouped.get("待補資料", 0), "evaluating": grouped.get("評估中", 0), "scheduled": grouped.get("已列入排程", 0), "unread": unread}


def get_notifications(user: dict) -> list[dict]:
    """站內通知：需求提報與付費 AI 工具申請兩個分頁的通知合在一起，新的在前。"""
    with connect() as db:
        items = [
            {**dict(row), "kind": "request"}
            for row in db.execute(
                "SELECT notifications.*, submissions.request_no FROM notifications "
                "JOIN submissions ON submissions.id=notifications.request_id "
                "WHERE submissions.requester_username=? ORDER BY notifications.created_at DESC, notifications.id DESC",
                (user["username"],),
            )
        ]
        items += [{**item, "kind": "ai"} for item in ai_tools.notifications(db, user)]
        # 管理部：付費 AI 工具的評估提醒（評估日前 7 天、逾期）
        items += [{**item, "kind": "ai-admin"} for item in ai_evaluations.admin_notices(db, user)]
    return sorted(items, key=lambda item: item["created_at"], reverse=True)


def mark_notification_read(notification_id: int, user: dict) -> bool:
    with connect() as db:
        row = db.execute(
            "SELECT notifications.id FROM notifications "
            "JOIN submissions ON submissions.id=notifications.request_id "
            "WHERE notifications.id=? AND submissions.requester_username=?",
            (notification_id, user["username"]),
        ).fetchone()
        if not row:
            return False
        db.execute("UPDATE notifications SET is_read=1 WHERE id=?", (notification_id,))
    return True


def exporter_name(user: dict) -> str:
    return f"{user.get('name') or user['username']}（{user['username']}）"


def ai_read(action, *args):
    with connect() as db:
        return action(db, *args)


def ai_write(action, *args):
    """One ai_tools change per transaction; its notifications and file cleanup run only after the commit."""
    with connect() as db:
        result, followups = action(db, *args)
    for followup in followups:
        followup()
    return result


def parse_multipart(headers, body: bytes) -> tuple[dict, list[dict]]:
    envelope = f"Content-Type: {headers.get('Content-Type')}\r\nMIME-Version: 1.0\r\n\r\n".encode() + body
    message = BytesParser(policy=default).parsebytes(envelope)
    payload, files = {}, []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        content = part.get_payload(decode=True) or b""
        if name == "payload":
            payload = json.loads(content.decode("utf-8"))
        elif filename:
            files.append({"filename": filename, "content_type": part.get_content_type(), "content": content})
    return payload, files


class Handler(BaseHTTPRequestHandler):
    server_version = "RequestSystem/2.0"

    def log_message(self, fmt, *args): print(f"[{self.log_date_time_string()}] {fmt % args}")

    def json(self, data, status=HTTPStatus.OK):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff"); self.end_headers(); self.wfile.write(body)

    def redirect(self, location: str, *cookies: str):
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def html_error(self, message: str, status=HTTPStatus.UNAUTHORIZED):
        body = (
            "<!doctype html><html lang='zh-Hant'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>登入失敗｜需求提報系統</title><body style='font-family:system-ui;"
            "background:#f5f6f8'><main style='max-width:520px;margin:12vh auto;background:#fff;"
            "padding:36px;border-radius:16px'><h1>無法進入需求提報系統</h1>"
            f"<p>{html.escape(message)}</p><a href='/login'>重新登入</a></main></body></html>"
        ).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def logged_out(self):
        body = (
            "<!doctype html><html lang='zh-Hant'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>已登出｜需求提報系統</title><body style='font-family:system-ui;"
            "background:#f5f6f8'><main style='max-width:520px;margin:12vh auto;background:#fff;"
            "padding:36px;border-radius:16px'><h1>已完成登出</h1>"
            "<p>需求提報系統與示範中央帳號的登入狀態均已清除。</p>"
            "<a href='/login'>重新登入</a></main></body></html>"
        ).encode()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def todo_sync_allowed(self) -> bool:
        """/internal/todo/* 的把關：沒設定金鑰＝功能關閉（404）；金鑰不對＝401。回傳 True 才可以繼續。"""
        if not TODO_SYNC_KEY:
            self.json({"error": "找不到路徑"}, HTTPStatus.NOT_FOUND)
            return False
        if not hmac.compare_digest(self.headers.get("X-Internal-Api-Key", "").encode(), TODO_SYNC_KEY.encode()):
            self.json({"error": "金鑰不正確"}, HTTPStatus.UNAUTHORIZED)
            return False
        return True

    def todo_requests(self):
        if not self.todo_sync_allowed(): return
        payload, _files = self.read_body()
        include = payload.get("include") if isinstance(payload, dict) else None
        with connect() as db:
            self.json({"items": todo_export.export_requests(db, include if isinstance(include, list) else [])})

    def todo_attachment(self, attachment_id: int):
        if not self.todo_sync_allowed(): return
        with connect() as db:
            row = todo_export.find_attachment(db, attachment_id)
        if not row: return self.json({"error": "找不到附件"}, HTTPStatus.NOT_FOUND)
        self.send_file(UPLOAD_DIR / row["request_no"] / row["stored_name"], row["original_name"], row["content_type"], True)

    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_BODY_BYTES:
            raise OverflowError("附件總大小超過系統上限")
        body = self.rfile.read(length)
        if self.headers.get("Content-Type", "").startswith("multipart/form-data"):
            return parse_multipart(self.headers, body)
        return json.loads(body or b"{}"), []

    def do_GET(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/health": return self.json({"status": "ok"})
            if parsed.path == "/login":
                try:
                    return_to = (parse_qs(parsed.query).get("next") or ["/"])[0]
                    location, cookie = start_login(self.headers, return_to)
                except AuthenticationError as exc:
                    return self.html_error(str(exc), HTTPStatus.SERVICE_UNAVAILABLE)
                return self.redirect(location, cookie)
            if parsed.path == "/auth/callback":
                try:
                    _user, session_cookie, return_to = finish_login(self.headers, parse_qs(parsed.query))
                except AuthenticationError as exc:
                    return self.html_error(str(exc))
                return self.redirect(return_to, session_cookie, delete_cookie_header(STATE_COOKIE_NAME))
            if parsed.path == "/logout":
                return self.redirect(logout_url(self.headers), delete_cookie_header(SESSION_COOKIE_NAME))
            if parsed.path == "/logged-out":
                return self.logged_out()
            if parsed.path == "/portal":
                return self.redirect(f"{iam_public_origin(self.headers)}/portal")
            match = re.fullmatch(r"/internal/todo/attachments/(\d+)", parsed.path)
            if match:
                return self.todo_attachment(int(match.group(1)))

            user = current_user(self.headers)
            if not user:
                if parsed.path.startswith("/api/"):
                    return self.json({"error": "請先登入"}, HTTPStatus.UNAUTHORIZED)
                return_to = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                return self.redirect(f"/login?next={quote(return_to, safe='')}")
            if parsed.path == "/api/me":
                return self.json({
                    "username": user["username"],
                    "name": user.get("name") or user["username"],
                    "department": user.get("department", ""),
                    "email": user.get("email", ""),
                    "role": "admin" if is_admin(user) else "user",
                })
            if parsed.path == "/api/requests": return self.json({"items": list_submissions(parse_qs(parsed.query), user)})
            if parsed.path == "/api/stats": return self.json(get_stats(user))
            if parsed.path == "/api/notifications": return self.json({"items": get_notifications(user)})
            match = re.fullmatch(r"/api/requests/(\d+)", parsed.path)
            if match:
                item = get_submission(int(match.group(1)), user)
                return self.json(item or {"error": "找不到需求"}, HTTPStatus.OK if item else HTTPStatus.NOT_FOUND)
            match = re.fullmatch(r"/api/requests/(\d+)/export\.pdf", parsed.path)
            if match:
                item = get_submission(int(match.group(1)), user)
                if not item: return self.json({"error": "找不到需求"}, HTTPStatus.NOT_FOUND)
                return self.send_pdf(lambda: pdf_export.request_pdf(item, exporter_name(user)), item["request_no"] or f"REQ-{item['id']}")
            match = re.fullmatch(r"/api/attachments/(\d+)", parsed.path)
            if match:
                force_download = parse_qs(parsed.query).get("download", [""])[0] == "1"
                return self.download_attachment(int(match.group(1)), user, force_download)
            if parsed.path.startswith("/api/ai/"):
                return self.ai_get(parsed.path, parse_qs(parsed.query), user)
            return self.static(parsed.path)
        except PermissionError as exc:
            self.json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
        except Exception as exc:
            self.log_error("GET %s failed: %s", parsed.path, exc)
            self.json({"error": "系統處理失敗"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if path == "/internal/todo/requests": return self.todo_requests()
            reply_match = re.fullmatch(r"/api/requests/(\d+)/replies", path)
            ai_path = path.startswith("/api/ai/")
            if path != "/api/requests" and not reply_match and not ai_path: return self.json({"error": "找不到路徑"}, HTTPStatus.NOT_FOUND)
            user = current_user(self.headers)
            if not user: return self.json({"error": "請先登入"}, HTTPStatus.UNAUTHORIZED)
            payload, files = self.read_body()
            if ai_path:
                return self.ai_post(path, payload, files, user)
            if reply_match:
                item = add_reply(int(reply_match.group(1)), payload, files, user)
                return self.json(item or {"error": "找不到需求"}, HTTPStatus.CREATED if item else HTTPStatus.NOT_FOUND)
            return self.json(create_submission(payload, files, user), HTTPStatus.CREATED)
        except PermissionError as exc: self.json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
        except OverflowError as exc: self.json({"error": str(exc)}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        except (ValueError, json.JSONDecodeError) as exc: self.json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.log_error("POST failed: %s", exc)
            self.json({"error": "送出需求失敗"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_PATCH(self):
        parsed = urlparse(self.path).path
        try:
            user = current_user(self.headers)
            if not user: return self.json({"error": "請先登入"}, HTTPStatus.UNAUTHORIZED)
            read_match = re.fullmatch(r"/api/notifications/(\d+)/read", parsed)
            if read_match:
                found = mark_notification_read(int(read_match.group(1)), user)
                return self.json({"ok": found} if found else {"error": "找不到通知"}, HTTPStatus.OK if found else HTTPStatus.NOT_FOUND)
            if parsed.startswith("/api/ai/"):
                payload, _files = self.read_body()
                return self.ai_patch(parsed, payload, user)
            match = re.fullmatch(r"/api/requests/(\d+)", parsed)
            if not match: return self.json({"error": "找不到路徑"}, HTTPStatus.NOT_FOUND)
            payload, files = self.read_body()
            item = update_submission(int(match.group(1)), payload, user, files)
            return self.json(item or {"error": "找不到需求"}, HTTPStatus.OK if item else HTTPStatus.NOT_FOUND)
        except PermissionError as exc: self.json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
        except OverflowError as exc: self.json({"error": str(exc)}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        except (ValueError, json.JSONDecodeError) as exc: self.json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.log_error("PATCH failed: %s", exc)
            self.json({"error": "更新需求失敗"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_DELETE(self):
        path = urlparse(self.path).path
        try:
            user = current_user(self.headers)
            if not user: return self.json({"error": "請先登入"}, HTTPStatus.UNAUTHORIZED)
            match = re.fullmatch(r"/api/ai/applications/(\d+)", path)
            if not match: return self.json({"error": "找不到路徑"}, HTTPStatus.NOT_FOUND)
            result = ai_write(ai_tools.delete_application, int(match.group(1)), user, UPLOAD_DIR)
            return self.json(result or {"error": "找不到申請"}, HTTPStatus.OK if result else HTTPStatus.NOT_FOUND)
        except PermissionError as exc: self.json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
        except ValueError as exc: self.json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.log_error("DELETE failed: %s", exc)
            self.json({"error": "刪除失敗"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    # ── 付費 AI 工具申請分頁（規則在 ai_tools.py）─────────────────────

    def ai_get(self, path: str, query: dict[str, list[str]], user: dict):
        if path == "/api/ai/options": return self.json(ai_tools.options())
        if path == "/api/ai/people":
            if not is_admin(user): raise PermissionError("只有管理部可以查看人員名單")
            people = requester_names.directory()
            if people is None:
                return self.json({"error": "暫時無法向中央 IAM 取得人員名單，請稍後再試"}, HTTPStatus.SERVICE_UNAVAILABLE)
            return self.json({"items": [{key: p[key] for key in ("username", "name", "department")} for p in people if p["active"]]})
        if path == "/api/ai/applications": return self.json(ai_read(ai_tools.list_applications, query, user))
        if path == "/api/ai/export.csv":
            body = ai_read(ai_tools.export_csv, query, user)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", "attachment; filename=ai-applications.csv")
            self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(body)
            return
        match = re.fullmatch(r"/api/ai/applications/(\d+)", path)
        if match:
            item = ai_read(ai_tools.get, int(match.group(1)), user)
            return self.json(item or {"error": "找不到申請"}, HTTPStatus.OK if item else HTTPStatus.NOT_FOUND)
        match = re.fullmatch(r"/api/ai/applications/(\d+)/export\.pdf", path)
        if match:
            item = ai_read(ai_tools.get, int(match.group(1)), user)
            if not item: return self.json({"error": "找不到申請"}, HTTPStatus.NOT_FOUND)
            return self.send_pdf(lambda: pdf_export.ai_application_pdf(item, is_admin(user), exporter_name(user)), item["application_no"])
        match = re.fullmatch(r"/api/ai/attachments/(\d+)", path)
        if match:
            found = ai_read(ai_tools.attachment, int(match.group(1)), user, UPLOAD_DIR)
            if not found: return self.json({"error": "找不到附件"}, HTTPStatus.NOT_FOUND)
            return self.send_file(*found, None, query.get("download", [""])[0] == "1")
        return self.json({"error": "找不到路徑"}, HTTPStatus.NOT_FOUND)

    def ai_post(self, path: str, payload: dict, files: list[dict], user: dict):
        if path == "/api/ai/applications":
            return self.json(ai_write(ai_tools.create_application, payload, user), HTTPStatus.CREATED)
        match = re.fullmatch(r"/api/ai/applications/(\d+)/(assignments|service-dates|approved-seats|period|anomalies)", path)
        if match:
            action = {
                "assignments": ai_evaluations.assign_seat, "service-dates": ai_evaluations.update_service_dates,
                "approved-seats": ai_evaluations.set_approved_seats, "period": ai_evaluations.adjust_period,
                "anomalies": ai_evaluations.create_anomaly,
            }[match.group(2)]
            item = ai_write(action, int(match.group(1)), payload, user)
            return self.json(item or {"error": "找不到申請"}, HTTPStatus.OK if item else HTTPStatus.NOT_FOUND)
        match = re.fullmatch(r"/api/ai/applications/(\d+)/(assignments|evaluations)/(\d+)/(release|complete|seat-change)", path)
        if match:
            action = {
                ("assignments", "release"): ai_evaluations.release_seat,
                ("evaluations", "complete"): ai_evaluations.complete_evaluation,
                ("evaluations", "seat-change"): ai_evaluations.confirm_seat_change,
            }.get((match.group(2), match.group(4)))
            if not action: return self.json({"error": "找不到路徑"}, HTTPStatus.NOT_FOUND)
            item = ai_write(action, int(match.group(1)), int(match.group(3)), payload, user)
            return self.json(item or {"error": "找不到申請"}, HTTPStatus.OK if item else HTTPStatus.NOT_FOUND)
        match = re.fullmatch(r"/api/ai/applications/(\d+)/(cancel|review|status|messages)", path)
        if not match: return self.json({"error": "找不到路徑"}, HTTPStatus.NOT_FOUND)
        application_id, action = int(match.group(1)), match.group(2)
        if action == "cancel": item = ai_write(ai_tools.cancel_application, application_id, user)
        elif action == "review": item = ai_write(ai_tools.review_application, application_id, payload, user)
        elif action == "status": item = ai_write(ai_tools.change_status, application_id, payload, user)
        else: item = ai_write(ai_tools.add_message, application_id, payload, files, user, UPLOAD_DIR)
        status = HTTPStatus.CREATED if action == "messages" else HTTPStatus.OK
        return self.json(item or {"error": "找不到申請"}, status if item else HTTPStatus.NOT_FOUND)

    def ai_patch(self, path: str, payload: dict, user: dict):
        match = re.fullmatch(r"/api/ai/admin-notices/(\d+)/read", path)
        if match:
            found = ai_read(ai_evaluations.mark_admin_notice_read, int(match.group(1)), user)
            return self.json({"ok": found} if found else {"error": "找不到通知"}, HTTPStatus.OK if found else HTTPStatus.NOT_FOUND)
        match = re.fullmatch(r"/api/ai/notifications/(\d+)/read", path)
        if match:
            found = ai_read(ai_tools.mark_notification_read, int(match.group(1)), user)
            return self.json({"ok": found} if found else {"error": "找不到通知"}, HTTPStatus.OK if found else HTTPStatus.NOT_FOUND)
        match = re.fullmatch(r"/api/ai/applications/(\d+)", path)
        if not match: return self.json({"error": "找不到路徑"}, HTTPStatus.NOT_FOUND)
        item = ai_write(ai_tools.update_application, int(match.group(1)), payload, user)
        return self.json(item or {"error": "找不到申請"}, HTTPStatus.OK if item else HTTPStatus.NOT_FOUND)

    def send_pdf(self, render, number: str):
        """產生並下載 PDF；伺服器缺少字型或元件時回 503 與原因，不送出壞掉的檔案。"""
        try:
            body = render()
        except pdf_export.PdfUnavailable as exc:
            return self.json({"error": str(exc)}, HTTPStatus.SERVICE_UNAVAILABLE)
        name = pdf_export.filename(number)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(name)}")
        self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(body)

    def download_attachment(self, attachment_id: int, user: dict, force_download: bool = False):
        scope_sql, scope_values = _scope_sql(user, "submissions.requester_username")
        with connect() as db:
            row = db.execute(
                "SELECT attachments.*, submissions.request_no FROM attachments "
                "JOIN submissions ON submissions.id=attachments.request_id "
                f"WHERE attachments.id=?{scope_sql}",
                [attachment_id, *scope_values],
            ).fetchone()
        if not row: return self.json({"error": "找不到附件"}, HTTPStatus.NOT_FOUND)
        self.send_file(UPLOAD_DIR / row["request_no"] / row["stored_name"], row["original_name"], row["content_type"], force_download)

    def send_file(self, target: Path, original_name: str, stored_type: str | None, force_download: bool = False):
        """Serve an uploaded file: inline when the extension is safe to show, otherwise as a download."""
        target = target.resolve()
        target.relative_to(UPLOAD_DIR.resolve())
        if not target.is_file(): return self.json({"error": "附件不存在"}, HTTPStatus.NOT_FOUND)
        inline_type = None if force_download else inline_content_type(original_name)
        text_body = inline_text_body(target) if inline_type and inline_type.startswith("text/") else None
        if inline_type and inline_type.startswith("text/") and text_body is None:
            inline_type = None  # 過大或無法判斷編碼，退回下載
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", inline_type or stored_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(text_body) if text_body is not None else target.stat().st_size))
        self.send_header("Content-Disposition", f"{'inline' if inline_type else 'attachment'}; filename*=UTF-8''{quote(original_name)}")
        self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Cache-Control", "private, no-store")
        # sandbox 會讓 Chrome 內建 PDF 檢視器無法載入，PDF 以外的內嵌類型才加上
        if inline_type and inline_type != "application/pdf": self.send_header("Content-Security-Policy", "sandbox")
        self.end_headers()
        if text_body is not None: self.wfile.write(text_body)
        else:
            with target.open("rb") as source: shutil.copyfileobj(source, self.wfile)

    def static(self, path: str):
        relative = "index.html" if path in ("", "/") else unquote(path.lstrip("/"))
        target = (STATIC_DIR / relative).resolve()
        try: target.relative_to(STATIC_DIR.resolve())
        except ValueError: return self.send_error(HTTPStatus.FORBIDDEN)
        if not target.is_file(): return self.send_error(HTTPStatus.NOT_FOUND)
        body = target.read_bytes(); kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK); self.send_header("Content-Type", f"{kind}; charset=utf-8" if kind.startswith("text/") or kind == "application/javascript" else kind)
        self.send_header("Content-Length", str(len(body))); self.send_header("X-Content-Type-Options", "nosniff"); self.end_headers(); self.wfile.write(body)


def run():
    init_db(); server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"需求提報系統已啟動：http://{HOST}:{PORT}")
    import calendar_sync  # 在這裡才載入：calendar_sync 要 import app，放在檔案開頭會互相循環
    calendar_sync.start()  # AI 工具使用期間同步到申請人的行事曆（連不上中央 IAM 只是這一輪失敗）
    import evaluation_reminders
    evaluation_reminders.start()  # 評估日前 7 天與逾期提醒管理部（失敗下一輪再試）
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        calendar_sync.stop()
        evaluation_reminders.stop()
        server.server_close()


if __name__ == "__main__": run()
