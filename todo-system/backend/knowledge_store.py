"""管理部知識庫的資料存取：學習設定、知識條目正本、學習工作與紀錄、已學過的附件、RAG 推送狀態。

條目只增不刪（資料庫帳號沒有 DELETE 權限）：被管理者刪掉的條目留著標記 state=deleted，之後的自動學習才知道「這個不要再學回來」；
來源卡片被刪掉而自動移除的是 state=removed。managed 記下「管理者整理過」（edited／created）：自動學習不會蓋掉這些條目。
"""

import re
import unicodedata
from datetime import datetime

import psycopg2.errors
import psycopg2.extras

from .database import cursor, transaction
from .errors import ApiError

KINDS = ("status", "change", "attachment", "term", "style", "people")
KIND_LABELS = {
    "status": "系統狀態", "change": "功能改變", "attachment": "附件知識", "term": "名詞", "style": "月報寫法", "people": "人員與職責",
}
# 比對「同一件事」要連標題一起看的類型：一個系統只有一條「目前狀態」，但可以有很多條功能改變、附件知識。
SUBJECT_ONLY_KINDS = ("status", "term", "people")
STATES = ("active", "disabled", "removed", "deleted")
MAX_SUBJECT, MAX_TITLE, MAX_BODY, MAX_NOTE = 120, 200, 4000, 1000
RUN_COLUMNS = (
    "id, kind, status, progress, step, error, window_start, window_end, trigger, source_ref, created_by, created_by_name, created_at, started_at, "
    "finished_at, cards_seen, comments_seen, attachments_seen, added, updated, merged, skipped, removed, dropped, rag_status, rag_generation, rag_error"
)
COUNTERS = ("added", "updated", "merged", "skipped", "removed", "dropped")


def iso(value):
    return value.isoformat() if value is not None else None


def ref_of(entry_id: int) -> str:
    """RAG 裡這條知識的 external_ref，也是月報依據裡的代號（K12）。"""
    return f"K{entry_id}"


def entry_id_of(ref: str) -> int | None:
    match = re.fullmatch(r"K(\d{1,12})", str(ref or "").strip())
    return int(match.group(1)) if match else None


def normalize(text: str) -> str:
    """比對「是不是同一件事」用：全形半形統一、大小寫統一、空白與標點不計。"""
    text = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"[\s\-_·・／/、，,。.:：;；()（）\[\]【】「」『』\"'`]+", "", text)


# ── 設定 ────────────────────────────────────────────────────────────────

def get_settings() -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT enabled, run_time, excluded_board_ids, initial_done_at, updated_at, updated_by FROM knowledge_settings")
        row = cur.fetchone()
    return {
        "enabled": row["enabled"], "runTime": row["run_time"], "excludedBoardIds": [int(item) for item in row["excluded_board_ids"]],
        "initialDoneAt": iso(row["initial_done_at"]), "updatedAt": iso(row["updated_at"]), "updatedBy": row["updated_by"],
    }


def save_settings(enabled: bool, run_time: str, excluded_board_ids: list[int], username: str) -> dict:
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", run_time or ""):
        raise ApiError("每天開始學習的時間要寫成 HH:MM（例如 18:00）", 422)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT id FROM boards WHERE id = ANY(%s)", (list(excluded_board_ids),))
        known = sorted(row["id"] for row in cur.fetchall())
        if enabled:
            cur.execute("SELECT initial_done_at FROM knowledge_settings")
            if cur.fetchone()["initial_done_at"] is None:
                raise ApiError("還沒有做過「初次學習」，不能開啟每日自動學習。請先執行初次學習、到 RAG 確認內容與權限都正確。", 409)
        cur.execute(
            "UPDATE knowledge_settings SET enabled = %s, run_time = %s, excluded_board_ids = %s, updated_at = now(), updated_by = %s",
            (enabled, run_time, psycopg2.extras.Json(known), username),
        )
    return get_settings()


def mark_initial_done() -> None:
    with transaction() as conn:
        cursor(conn).execute("UPDATE knowledge_settings SET initial_done_at = COALESCE(initial_done_at, now())")


# ── 條目 ────────────────────────────────────────────────────────────────

ENTRY_COLUMNS = (
    "id, kind, subject, title, body, state, managed, sources, note, revision, created_at, created_run, updated_at, updated_run, updated_by"
)


def entry_view(row) -> dict:
    return {
        "id": row["id"], "ref": ref_of(row["id"]), "kind": row["kind"], "kindLabel": KIND_LABELS[row["kind"]], "subject": row["subject"],
        "title": row["title"], "body": row["body"], "state": row["state"], "managed": row["managed"], "sources": row["sources"],
        "note": row["note"], "revision": row["revision"], "createdAt": iso(row["created_at"]), "updatedAt": iso(row["updated_at"]),
        "updatedBy": row["updated_by"], "createdRun": row["created_run"], "updatedRun": row["updated_run"],
    }


def get_entry(entry_id: int) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {ENTRY_COLUMNS} FROM knowledge_entries WHERE id = %s", (entry_id,))
        row = cur.fetchone()
    return entry_view(row) if row else None


def get_entries(ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {ENTRY_COLUMNS} FROM knowledge_entries WHERE id = ANY(%s)", (list(ids),))
        return {row["id"]: entry_view(row) for row in cur.fetchall()}


def list_entries(*, kind: str | None = None, state: str | None = None, managed: str | None = None, query: str = "", limit: int = 200, offset: int = 0) -> dict:
    where, params = ["true"], []
    for column, value, allowed in (("kind", kind, KINDS), ("state", state, STATES), ("managed", managed, ("auto", "edited", "created"))):
        if value:
            if value not in allowed:
                raise ApiError(f"篩選條件不正確：{column}", 422)
            where.append(f"{column} = %s")
            params.append(value)
    if query.strip():
        where.append("(title ILIKE %s OR body ILIKE %s OR subject ILIKE %s)")
        like = f"%{query.strip()}%"
        params += [like, like, like]
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT count(*) AS n FROM knowledge_entries WHERE {' AND '.join(where)}", params)
        total = cur.fetchone()["n"]
        cur.execute(
            f"SELECT {ENTRY_COLUMNS} FROM knowledge_entries WHERE {' AND '.join(where)} ORDER BY updated_at DESC, id DESC LIMIT %s OFFSET %s",
            [*params, min(max(limit, 1), 500), max(offset, 0)],
        )
        return {"total": total, "entries": [entry_view(row) for row in cur.fetchall()]}


def counts() -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT kind, state, managed, count(*) AS n FROM knowledge_entries GROUP BY kind, state, managed")
        rows = cur.fetchall()
    return {
        "active": sum(r["n"] for r in rows if r["state"] == "active"),
        "disabled": sum(r["n"] for r in rows if r["state"] == "disabled"),
        "managed": sum(r["n"] for r in rows if r["state"] == "active" and r["managed"] != "auto"),
        "byKind": {kind: sum(r["n"] for r in rows if r["kind"] == kind and r["state"] == "active") for kind in KINDS},
    }


def active_entries() -> list[dict]:
    """要推送到 RAG 的條目（使用中的）。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {ENTRY_COLUMNS} FROM knowledge_entries WHERE state = 'active' ORDER BY id")
        return [entry_view(row) for row in cur.fetchall()]


def entries_for_matching() -> list[dict]:
    """自動學習比對「是不是同一件事」用：所有狀態的條目（管理者刪掉、停用的也要看，才不會學回來）。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {ENTRY_COLUMNS} FROM knowledge_entries ORDER BY id")
        return [entry_view(row) for row in cur.fetchall()]


def insert_entry(kind: str, subject: str, title: str, body: str, sources: list, *, run_id: int | None, managed: str = "auto", actor: str = "system", note: str = "") -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            f"INSERT INTO knowledge_entries (kind, subject, title, body, sources, managed, note, created_run, updated_run, updated_by) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {ENTRY_COLUMNS}",
            (kind, subject[:MAX_SUBJECT], title[:MAX_TITLE], body[:MAX_BODY], psycopg2.extras.Json(sources), managed, note[:MAX_NOTE], run_id, run_id, actor),
        )
        return entry_view(cur.fetchone())


def insert_admin_entries(entries: list[dict], *, actor: str) -> list[dict]:
    """管理者一次新增多條知識（RAG 把一個檔案切成數段放進來）：全部在同一個交易裡寫入，任何一條失敗整批
    都不留下，不會有半份檔案。每條各記一筆「管理者新增」的學習紀錄。entries 的每一項要有 kind、title、
    body、note（長度都已經在呼叫端檢查過）。"""
    created = []
    with transaction() as conn:
        cur = cursor(conn)
        for item in entries:
            cur.execute(
                f"INSERT INTO knowledge_entries (kind, subject, title, body, sources, managed, note, created_run, updated_run, updated_by) "
                f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {ENTRY_COLUMNS}",
                (item["kind"], item["title"][:MAX_SUBJECT], item["title"][:MAX_TITLE], item["body"][:MAX_BODY], psycopg2.extras.Json([]),
                 "created", item["note"][:MAX_NOTE], None, None, actor),
            )
            entry = entry_view(cur.fetchone())
            cur.execute(
                "INSERT INTO knowledge_run_items (run_id, entry_id, action, kind, title, reason, before, after, sources, actor) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (None, entry["id"], "admin_created", item["kind"], item["title"][:200], "", "", item["body"][:4000], psycopg2.extras.Json([]), actor),
            )
            created.append(entry)
    return created


def update_entry(entry_id: int, *, run_id: int | None = None, actor: str = "system", **fields) -> dict | None:
    allowed = {"subject", "title", "body", "state", "managed", "sources", "note"}
    assert set(fields) <= allowed, set(fields) - allowed
    sets, values = [], []
    for name, value in fields.items():
        sets.append(f"{name} = %s")
        values.append(psycopg2.extras.Json(value) if name == "sources" else value)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            f"UPDATE knowledge_entries SET {', '.join(sets)}, revision = revision + 1, updated_at = now(), updated_run = %s, updated_by = %s "
            f"WHERE id = %s RETURNING {ENTRY_COLUMNS}",
            [*values, run_id, actor, entry_id],
        )
        row = cur.fetchone()
    return entry_view(row) if row else None


def card_ids_alive(card_ids: set[int]) -> set[int]:
    if not card_ids:
        return set()
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT id FROM cards WHERE id = ANY(%s)", (sorted(card_ids),))
        return {row["id"] for row in cur.fetchall()}


# ── 學習工作與紀錄 ──────────────────────────────────────────────────────

def run_view(row) -> dict:
    return {
        "id": row["id"], "kind": row["kind"], "status": row["status"], "progress": row["progress"], "step": row["step"], "error": row["error"],
        "windowStart": iso(row["window_start"]), "windowEnd": iso(row["window_end"]), "trigger": row["trigger"], "sourceRef": row["source_ref"],
        "createdBy": row["created_by"], "createdByName": row["created_by_name"] or row["created_by"], "createdAt": iso(row["created_at"]),
        "startedAt": iso(row["started_at"]), "finishedAt": iso(row["finished_at"]),
        "cardsSeen": row["cards_seen"], "commentsSeen": row["comments_seen"], "attachmentsSeen": row["attachments_seen"],
        "added": row["added"], "updated": row["updated"], "merged": row["merged"], "skipped": row["skipped"], "removed": row["removed"], "dropped": row["dropped"],
        "ragStatus": row["rag_status"], "ragGeneration": row["rag_generation"], "ragError": row["rag_error"],
    }


def create_run(kind: str, trigger: str, username: str, name: str, *, window_start: datetime | None = None, source_ref: str = "") -> int:
    try:
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute(
                "INSERT INTO knowledge_runs (kind, trigger, created_by, created_by_name, window_start, source_ref, step) VALUES (%s, %s, %s, %s, %s, %s, '排隊中') RETURNING id",
                (kind, trigger, username, name, window_start, source_ref),
            )
            return cur.fetchone()["id"]
    except psycopg2.errors.UniqueViolation:
        raise ApiError("已經有一個學習工作在進行中，請等它結束。", 409) from None


def update_run(run_id: int, **fields) -> None:
    allowed = {
        "status", "progress", "step", "error", "window_start", "window_end", "cards_seen", "comments_seen", "attachments_seen", "rag_status",
        "rag_generation", "rag_error", "queue_case_id", "queue_priority", "started_at", "finished_at", *COUNTERS,
    }
    assert set(fields) <= allowed, set(fields) - allowed
    sets = ", ".join(f"{name} = %s" for name in fields)
    with transaction() as conn:
        cursor(conn).execute(f"UPDATE knowledge_runs SET {sets} WHERE id = %s", [*fields.values(), run_id])


def touch_started(run_id: int) -> None:
    with transaction() as conn:
        cursor(conn).execute("UPDATE knowledge_runs SET status = 'running', started_at = now(), step = '準備資料', progress = 2 WHERE id = %s", (run_id,))


def finish_run(run_id: int, status: str, error: str = "", **fields) -> None:
    fields = {"status": status, "error": error[:500], **fields}
    sets = ", ".join(f"{name} = %s" for name in fields)
    with transaction() as conn:
        cursor(conn).execute(
            f"UPDATE knowledge_runs SET {sets}, finished_at = now(), progress = CASE WHEN %s IN ('done', 'skipped') THEN 100 ELSE progress END WHERE id = %s",
            [*fields.values(), status, run_id],
        )


def get_run(run_id: int) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {RUN_COLUMNS} FROM knowledge_runs WHERE id = %s", (run_id,))
        row = cur.fetchone()
    return run_view(row) if row else None


def list_runs(limit: int = 30, before_id: int | None = None) -> list[dict]:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            f"SELECT {RUN_COLUMNS} FROM knowledge_runs WHERE (%s::bigint IS NULL OR id < %s) ORDER BY id DESC LIMIT %s",
            (before_id, before_id, min(max(limit, 1), 100)),
        )
        return [run_view(row) for row in cur.fetchall()]


def active_run() -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {RUN_COLUMNS} FROM knowledge_runs WHERE status IN ('queued', 'running') ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
    return run_view(row) if row else None


def last_window_end() -> datetime | None:
    """內容學到哪裡了：最近一次成功的（每日、初次、立即）學習涵蓋到的時間；沒有就是還沒學過。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT max(window_end) AS ended FROM knowledge_runs WHERE status IN ('done', 'skipped') AND kind IN ('daily', 'initial', 'manual')")
        return cur.fetchone()["ended"]


def day_attempts(day_start: datetime) -> dict:
    """某一天（排程）已經跑過幾次、最近一次是什麼狀況：決定今天還要不要再開始、失敗後要不要重試。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT count(*) AS attempts, count(*) FILTER (WHERE status IN ('done', 'skipped')) AS finished, max(created_at) AS last_at "
            "FROM knowledge_runs WHERE trigger = 'schedule' AND kind = 'daily' AND created_at >= %s",
            (day_start,),
        )
        return dict(cur.fetchone())


def recover_interrupted() -> int:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "UPDATE knowledge_runs SET status = 'interrupted', error = '服務重新啟動，這次學習已中斷；下一次會從上次學到的地方接著學。', finished_at = now() "
            "WHERE status IN ('queued', 'running')"
        )
        return cur.rowcount


def item_view(row) -> dict:
    return {
        "id": row["id"], "runId": row["run_id"], "occurredAt": iso(row["occurred_at"]), "entryId": row["entry_id"],
        "ref": ref_of(row["entry_id"]) if row["entry_id"] else None, "action": row["action"], "kind": row["kind"],
        "kindLabel": KIND_LABELS.get(row["kind"], ""), "title": row["title"], "reason": row["reason"], "before": row["before"], "after": row["after"],
        "sources": row["sources"], "actor": row["actor"],
    }


def add_item(run_id: int | None, action: str, *, entry_id: int | None = None, kind: str = "", title: str = "", reason: str = "", before: str = "",
             after: str = "", sources: list | None = None, actor: str = "system") -> None:
    with transaction() as conn:
        cursor(conn).execute(
            "INSERT INTO knowledge_run_items (run_id, entry_id, action, kind, title, reason, before, after, sources, actor) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (run_id, entry_id, action, kind, title[:200], reason[:500], before[:4000], after[:4000], psycopg2.extras.Json(sources or []), actor),
        )


def list_items(run_id: int) -> list[dict]:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT * FROM knowledge_run_items WHERE run_id = %s ORDER BY id", (run_id,))
        return [item_view(row) for row in cur.fetchall()]


def list_admin_items(limit: int = 60) -> list[dict]:
    """管理者在 RAG 做的整理（沒有對應的學習工作），新的在前。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT * FROM knowledge_run_items WHERE run_id IS NULL ORDER BY id DESC LIMIT %s", (min(max(limit, 1), 200),))
        return [item_view(row) for row in cur.fetchall()]


# ── 附件 ────────────────────────────────────────────────────────────────

def learned_attachment(attachment_id: int) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT attachment_id, content_sha256, status, reason FROM knowledge_attachments WHERE attachment_id = %s", (attachment_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def record_attachment(attachment_id: int, sha256: str, status: str, reason: str, chars: int, run_id: int | None) -> None:
    with transaction() as conn:
        cursor(conn).execute(
            "INSERT INTO knowledge_attachments (attachment_id, content_sha256, status, reason, chars, run_id) VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (attachment_id) DO UPDATE SET content_sha256 = EXCLUDED.content_sha256, status = EXCLUDED.status, reason = EXCLUDED.reason, "
            "chars = EXCLUDED.chars, learned_at = now(), run_id = EXCLUDED.run_id",
            (attachment_id, sha256, status, reason[:300], chars, run_id),
        )


# ── RAG 推送狀態 ────────────────────────────────────────────────────────

def rag_state() -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT last_generation, last_manifest_sha256, pending, last_push_at, last_ok_at, last_error FROM knowledge_rag_state")
        row = cur.fetchone()
    return {
        "lastGeneration": row["last_generation"], "lastManifest": row["last_manifest_sha256"], "pending": row["pending"],
        "lastPushAt": iso(row["last_push_at"]), "lastOkAt": iso(row["last_ok_at"]), "lastError": row["last_error"],
    }


def update_rag_state(**fields) -> None:
    allowed = {"last_generation", "last_manifest_sha256", "pending", "last_push_at", "last_ok_at", "last_error"}
    assert set(fields) <= allowed, set(fields) - allowed
    sets = ", ".join(f"{name} = %s" for name in fields)
    with transaction() as conn:
        cursor(conn).execute(f"UPDATE knowledge_rag_state SET {sets}", list(fields.values()))


def report_learning(month_key: str) -> dict[int, dict]:
    """這個月每一筆最終版最近一次的學習結果（版本 → 狀態與數量），最終版繳交頁顯示用。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT DISTINCT ON (source_ref) id, source_ref, status, added, updated, merged, skipped, dropped, error, finished_at FROM knowledge_runs "
            "WHERE kind = 'report' AND source_ref LIKE %s ORDER BY source_ref, id DESC",
            (f"{month_key}#%",),
        )
        return {
            int(row["source_ref"].split("#")[1]): {
                "runId": row["id"], "status": row["status"], "added": row["added"], "updated": row["updated"], "merged": row["merged"],
                "skipped": row["skipped"], "dropped": row["dropped"], "error": row["error"], "finishedAt": iso(row["finished_at"]),
            }
            for row in cur.fetchall()
        }

