"""月報的資料存取：寫法設定、產生底稿的背景工作、底稿的每個版本、最終版繳交區。

底稿的內容一寫入就不再改（資料庫層只開放標記「刪除」，見 migration 0008、0009）：LLM 產生一版、人存檔再一版，
每一版都留得住；不滿意的版本可以刪（軟刪除：畫面上看不到，資料仍留著）。底稿只是參考；真正要交出去的是最終版繳交區裡的檔案。
"""

from datetime import date

import psycopg2.errors
import psycopg2.extras

from . import report_content
from .database import cursor, transaction
from .errors import ApiError

MAX_AXES, MAX_SYSTEMS, MAX_NAME = 12, 30, 40


def iso(value):
    return value.isoformat() if value is not None else None


# ── 寫法設定 ────────────────────────────────────────────────────────────

def get_settings() -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT team_name, axes, systems, updated_at, updated_by FROM report_settings")
        row = cur.fetchone()
    return {"teamName": row["team_name"], "axes": row["axes"], "systems": row["systems"], "updatedAt": iso(row["updated_at"]), "updatedBy": row["updated_by"]}


def _clean_names(values, label: str, minimum: int, maximum: int) -> list[str]:
    names: list[str] = []
    for value in values:
        name = " ".join(str(value).split())
        if not name:
            continue
        if len(name) > MAX_NAME:
            raise ApiError(f"{label}「{name[:10]}…」太長（最多 {MAX_NAME} 個字）", 422)
        if name in names:
            raise ApiError(f"{label}「{name}」重複了", 422)
        names.append(name)
    if not minimum <= len(names) <= maximum:
        raise ApiError(f"{label}要有 {minimum} 到 {maximum} 項" if minimum else f"{label}最多 {maximum} 項", 422)
    return names


def save_settings(team_name: str, axes: list[str], systems: list[str], username: str) -> dict:
    team = " ".join(team_name.split())
    if not 1 <= len(team) <= MAX_NAME:
        raise ApiError(f"團隊名稱要 1 到 {MAX_NAME} 個字", 422)
    axes = _clean_names(axes, "計畫主軸", 1, MAX_AXES)
    systems = _clean_names(systems, "系統", 0, MAX_SYSTEMS)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "UPDATE report_settings SET team_name = %s, axes = %s, systems = %s, updated_at = now(), updated_by = %s",
            (team, psycopg2.extras.Json(axes), psycopg2.extras.Json(systems), username),
        )
    return get_settings()


# ── 背景工作 ────────────────────────────────────────────────────────────

JOB_COLUMNS = "id, month, status, progress, step, error, created_by, created_by_name, created_at, started_at, finished_at, draft_version"


def job_view(row) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"], "month": f"{row['month'].year:04d}-{row['month'].month:02d}", "status": row["status"], "progress": row["progress"], "step": row["step"],
        "error": row["error"], "createdBy": row["created_by"], "createdByName": row["created_by_name"] or row["created_by"],
        "createdAt": iso(row["created_at"]), "startedAt": iso(row["started_at"]), "finishedAt": iso(row["finished_at"]), "draftVersion": row["draft_version"],
    }


def create_job(month: date, username: str, name: str) -> int:
    try:
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute("INSERT INTO report_jobs (month, created_by, created_by_name, step) VALUES (%s, %s, %s, '排隊中') RETURNING id", (month, username, name))
            return cur.fetchone()["id"]
    except psycopg2.errors.UniqueViolation:
        raise ApiError("這個月份已經有一個產生草稿的工作在進行中，請等它結束。", 409) from None


def update_job(job_id: int, **fields) -> None:
    allowed = {"status", "progress", "step", "error", "draft_version", "queue_case_id", "queue_priority", "started_at", "finished_at"}
    assert set(fields) <= allowed, set(fields) - allowed
    sets = ", ".join(f"{name} = %s" for name in fields)
    values = list(fields.values())
    with transaction() as conn:
        cursor(conn).execute(f"UPDATE report_jobs SET {sets} WHERE id = %s", [*values, job_id])


def touch_started(job_id: int) -> None:
    with transaction() as conn:
        cursor(conn).execute("UPDATE report_jobs SET status = 'running', started_at = now(), step = '準備資料', progress = 2 WHERE id = %s", (job_id,))


def finish_job(job_id: int, status: str, error: str = "", draft_version: int | None = None) -> None:
    with transaction() as conn:
        cursor(conn).execute(
            "UPDATE report_jobs SET status = %s, error = %s, draft_version = %s, finished_at = now(), progress = CASE WHEN %s = 'done' THEN 100 ELSE progress END WHERE id = %s",
            (status, error[:500], draft_version, status, job_id),
        )


def get_job(job_id: int) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {JOB_COLUMNS} FROM report_jobs WHERE id = %s", (job_id,))
        return job_view(cur.fetchone())


def latest_job(month: date) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {JOB_COLUMNS} FROM report_jobs WHERE month = %s ORDER BY id DESC LIMIT 1", (month,))
        return job_view(cur.fetchone())


def recover_interrupted() -> int:
    """服務啟動時：還在排隊或進行中的工作其實已經不在跑了（重啟把它們中斷了），標成「中斷」，畫面才不會一直顯示進行中。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "UPDATE report_jobs SET status = 'interrupted', error = '服務重新啟動，這次工作已中斷。請重新產生。', finished_at = now() WHERE status IN ('queued', 'running')"
        )
        return cur.rowcount


# ── 草稿（底稿）版本 ─────────────────────────────────────────────────────

DRAFT_COLUMNS = "version, source, content, facts, model, created_by, created_by_name, created_at"


def _draft(row, full: bool) -> dict:
    view = {
        "version": row["version"], "source": row["source"], "model": row["model"], "createdBy": row["created_by"],
        "createdByName": row["created_by_name"] or row["created_by"], "createdAt": iso(row["created_at"]),
        "pending": report_content.pending_count(row["content"]),
    }
    if full:
        view["content"], view["facts"] = row["content"], row["facts"]
    return view


def create_draft(month: date, source: str, content: dict, facts: dict, model: str, username: str, name: str) -> int:
    """新增一個版本（版本號是這個月份目前最大的加一，刪掉的版本號也算，不會重複使用；同一個月同時存檔用諮詢鎖排隊）。回傳版本號。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (month.toordinal(),))
        cur.execute("SELECT COALESCE(max(version), 0) + 1 AS next FROM report_drafts WHERE month = %s", (month,))
        version = cur.fetchone()["next"]
        cur.execute(
            "INSERT INTO report_drafts (month, version, source, content, facts, model, created_by, created_by_name) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (month, version, source, psycopg2.extras.Json(content), psycopg2.extras.Json(facts), model, username, name),
        )
        return version


def list_drafts(month: date) -> list[dict]:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {DRAFT_COLUMNS} FROM report_drafts WHERE month = %s AND deleted_at IS NULL ORDER BY version DESC", (month,))
        return [_draft(row, False) for row in cur.fetchall()]


def get_draft(month: date, version: int) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {DRAFT_COLUMNS} FROM report_drafts WHERE month = %s AND version = %s AND deleted_at IS NULL", (month, version))
        row = cur.fetchone()
    return _draft(row, True) if row else None


def delete_draft(month: date, version: int, username: str) -> bool:
    """刪掉這一版底稿（軟刪除）。已經刪過、或沒有這一版回 False。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "UPDATE report_drafts SET deleted_at = now(), deleted_by = %s WHERE month = %s AND version = %s AND deleted_at IS NULL",
            (username, month, version),
        )
        return cur.rowcount == 1


# ── 最終版繳交區 ────────────────────────────────────────────────────────

FINAL_COLUMNS = "version, filename, size_bytes, text_content, note, based_on_draft, submitted_by, submitted_by_name, submitted_at"
PREVIEW_CHARS = 500


def _final(row) -> dict:
    return {
        "version": row["version"], "filename": row["filename"], "size": row["size_bytes"], "note": row["note"], "basedOnDraft": row["based_on_draft"],
        "submittedBy": row["submitted_by"], "submittedByName": row["submitted_by_name"] or row["submitted_by"], "submittedAt": iso(row["submitted_at"]),
        "textLength": len(row["text_content"]), "preview": row["text_content"][:PREVIEW_CHARS],
    }


def add_final(month: date, filename: str, content: bytes, text: str, note: str, based_on: int | None, username: str, name: str) -> int:
    """繳交一份最終版（每次繳交是一筆，舊的繳交保留）。回傳這個月的繳交序號。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (-month.toordinal(),))
        cur.execute("SELECT COALESCE(max(version), 0) + 1 AS next FROM report_finals WHERE month = %s", (month,))
        version = cur.fetchone()["next"]
        cur.execute(
            "INSERT INTO report_finals (month, version, filename, content, size_bytes, text_content, note, based_on_draft, submitted_by, submitted_by_name) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (month, version, filename, psycopg2.Binary(content), len(content), text, note, based_on, username, name),
        )
        return version


def list_finals(month: date) -> list[dict]:
    """這個月沒被撤回的繳交（新的在前）；第一筆就是目前的最終版。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(f"SELECT {FINAL_COLUMNS} FROM report_finals WHERE month = %s AND withdrawn_at IS NULL ORDER BY version DESC", (month,))
        return [_final(row) for row in cur.fetchall()]


def get_final_file(month: date, version: int) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT filename, content FROM report_finals WHERE month = %s AND version = %s AND withdrawn_at IS NULL", (month, version))
        row = cur.fetchone()
    return {"filename": row["filename"], "content": bytes(row["content"])} if row else None


def withdraw_final(month: date, version: int, username: str) -> bool:
    """撤回一筆繳交（只標記，不刪）。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "UPDATE report_finals SET withdrawn_at = now(), withdrawn_by = %s WHERE month = %s AND version = %s AND withdrawn_at IS NULL",
            (username, month, version),
        )
        return cur.rowcount == 1


def _month_of(month_key: str) -> date:
    return date(int(month_key[:4]), int(month_key[5:7]), 1)


def get_final_text(month_key: str, version: int) -> dict | None:
    """最終版學習用：這一筆繳交（沒被撤回）的純文字。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT filename, text_content, based_on_draft FROM report_finals WHERE month = %s AND version = %s AND withdrawn_at IS NULL", (_month_of(month_key), version),
        )
        row = cur.fetchone()
    return {"filename": row["filename"], "text": row["text_content"], "basedOnDraft": row["based_on_draft"]} if row else None


def draft_text_for_final(month_key: str, version: int, render) -> str | None:
    """這一筆最終版標註「依據哪一版底稿修改」的話，把那一版底稿（沒被刪掉的）排成文字（render 是排版函式）。"""
    final = get_final_text(month_key, version)
    if not final or not final["basedOnDraft"]:
        return None
    draft = get_draft(_month_of(month_key), final["basedOnDraft"])
    return render(draft["content"]) if draft else None

