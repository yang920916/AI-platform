"""The conversation on a request: 管理部's replies and the requester's answers.

Each message can carry attachments (``attachments.message_id``), so 管理部 can see
which files came with which answer.  Only SQL lives here; saving the uploaded
files and the HTTP side stay in ``app.py``.
"""

from __future__ import annotations

import sqlite3

BODY_LIMIT = 2000
ADMIN_AUTHOR = "管理部"


def init_schema(db: sqlite3.Connection) -> None:
    created = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='request_messages'").fetchone() is None
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS request_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id INTEGER NOT NULL,
            author_role TEXT NOT NULL CHECK (author_role IN ('admin', 'user')),
            author_name TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (request_id) REFERENCES submissions(id) ON DELETE CASCADE
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_request_messages_request ON request_messages(request_id, id)")
    if "message_id" not in {row["name"] for row in db.execute("PRAGMA table_info(attachments)")}:
        db.execute("ALTER TABLE attachments ADD COLUMN message_id INTEGER REFERENCES request_messages(id) ON DELETE CASCADE")
    if created:
        # 上線前管理部的說明只存在 supplement_note；轉成第一則訊息，舊單的提報者才看得到、也才能回覆
        db.execute(
            "INSERT INTO request_messages (request_id, author_role, author_name, body, created_at) "
            "SELECT id, 'admin', ?, supplement_note, updated_at FROM submissions "
            "WHERE TRIM(COALESCE(supplement_note, '')) != ''",
            (ADMIN_AUTHOR,),
        )


def add_message(db: sqlite3.Connection, request_id: int, role: str, author: str, body: str, timestamp: str) -> int:
    return db.execute(
        "INSERT INTO request_messages (request_id, author_role, author_name, body, created_at) VALUES (?, ?, ?, ?, ?)",
        (request_id, role, author, body, timestamp),
    ).lastrowid


def list_messages(db: sqlite3.Connection, request_id: int) -> list[dict]:
    rows = db.execute(
        "SELECT id, author_role, author_name, body, created_at FROM request_messages WHERE request_id = ? ORDER BY id",
        (request_id,),
    )
    return [dict(row) for row in rows]


def requester_can_reply(db: sqlite3.Connection, request: sqlite3.Row) -> bool:
    """The requester answers after 管理部 has written; 待補資料 has its own 補件 form."""
    if request["status"] == "待補資料":
        return False
    return db.execute(
        "SELECT 1 FROM request_messages WHERE request_id = ? AND author_role = 'admin' LIMIT 1",
        (request["id"],),
    ).fetchone() is not None
