"""員工的訓練紀錄 → 本人的行事曆（中央 IAM）。

每筆訓練紀錄（課程名稱、日期）同步到該員工在中央 IAM 的行事曆（個人備忘錄），工具間首頁的月曆與
「行程總覽」因此看得到，點下去回到 EduTrack。規則：

  * 只給員工本人（工號就是中央 IAM 的帳號）；別人的訓練紀錄不會出現在你的行事曆。
  * 只同步最近 35 天以來與未來的紀錄（行事曆不需要整年的歷史）；被退回的、缺席的不同步。
  * 訓練日期是紀錄不是待辦，所以日期一過就標成完成（不會變成「已逾期」）。待審核的在標題註明。
  * 正本在這裡：使用者在行事曆裡只能看，不能改或刪。

做法是「整批對帳」：每次把「希望出現在行事曆的完整清單」送給中央 IAM，由它新增、更新、移除，
所以可以重送、可以中斷後自己補上。背景執行緒每隔一段時間看一次，清單真的不同才送（另外每隔一段
時間無論有沒有變動也送一次）。中央 IAM 連不上只是這一輪失敗、下一輪再試，申報與審核完全不受影響
（NEW_SUBSYSTEM_GUIDE.md §5）。
"""

import hashlib
import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone

import httpx

from backend.config import config
from backend.database import edutrack_db

logger = logging.getLogger(__name__)

CALENDAR_PATH = "/api/client-calendar-sync"
TITLE_PREFIX = "【教育訓練】"
LOOKBACK_DAYS = 35
LOOKAHEAD_DAYS = 365
STARTUP_DELAY_SECONDS = 8

_stop = threading.Event()
_thread: threading.Thread | None = None
_run_lock = threading.Lock()
_state_lock = threading.Lock()
_state: dict = {"lastRunAt": None, "lastOkAt": None, "lastError": None, "lastSummary": None, "entries": None}
_sent = {"digest": None, "full_at": 0.0}


class CalendarSyncError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def active() -> bool:
    return config.calendar_sync_enabled and bool(config.oauth_client_secret)


def status() -> dict:
    with _state_lock:
        snapshot = dict(_state)
    snapshot["enabled"] = active()
    snapshot["intervalSeconds"] = config.calendar_sync_interval_seconds
    return snapshot


def _hours_text(total_hours) -> str:
    return f"{float(total_hours or 0):g}"


def desired_entries(today: date | None = None) -> list[dict]:
    """目前「希望出現在行事曆」的完整清單：每筆（最近與未來的）訓練紀錄一筆，給該員工本人。"""
    today = today or date.today()
    first = (today - timedelta(days=LOOKBACK_DAYS)).isoformat()
    last = (today + timedelta(days=LOOKAHEAD_DAYS)).isoformat()
    with edutrack_db.connect() as conn:
        rows = conn.execute(
            "SELECT record_id, employee_id, title, training_date, total_hours, status FROM training_records "
            "WHERE status <> 'rejected' AND attendance = 'present' AND training_date >= ? AND training_date <= ? "
            "ORDER BY training_date, record_id",
            (first, last),
        ).fetchall()
    entries = []
    for row in rows:
        username = str(row["employee_id"] or "").strip().lower()
        try:
            day = date.fromisoformat(str(row["training_date"])[:10])
        except ValueError:
            continue  # 日期格式不對就略過這一筆，不讓整批失敗
        if not username:
            continue
        pending = "・待審核" if row["status"] == "pending" else ""
        entries.append(
            {
                "ref": f"record-{row['record_id']}",
                "username": username,
                "title": f"{TITLE_PREFIX}{row['title']}（{_hours_text(row['total_hours'])} 小時{pending}）",
                "date": day.isoformat(),
                "done": day < today,
                "path": "/",
            }
        )
    return entries


def push(entries: list[dict]) -> dict:
    try:
        response = httpx.post(
            f"{config.iam_internal_url}{CALENDAR_PATH}",
            json={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret, "entries": entries},
            timeout=config.calendar_sync_timeout_seconds,
        )
    except httpx.HTTPError:
        raise CalendarSyncError("暫時連不上中央 IAM") from None
    if response.status_code != 200:
        detail = ""
        try:
            detail = str(response.json().get("detail", ""))
        except ValueError:
            pass
        raise CalendarSyncError(f"中央 IAM 回傳錯誤（HTTP {response.status_code}）{detail}".strip())
    return response.json()


def run_once(force: bool = False) -> dict:
    """對帳一次。force=True 不看上次送出的內容，一律整批送。回傳 {ok, skipped?, summary?, error?}。"""
    if not active():
        return {"ok": False, "skipped": True, "error": "未啟用（EDUTRACK_CALENDAR_SYNC_ENABLED 或 EDUTRACK_CLIENT_SECRET）"}
    with _run_lock:
        now = time.monotonic()
        try:
            entries = desired_entries()
            digest = hashlib.sha256(json.dumps(entries, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            full_due = force or _sent["digest"] is None or now - _sent["full_at"] >= config.calendar_sync_full_seconds
            if not full_due and digest == _sent["digest"]:
                return {"ok": True, "skipped": True}
            summary = push(entries)
        except Exception as exc:  # noqa: BLE001 — 任何失敗都只是這一輪失敗，下一輪再試
            message = str(exc) if isinstance(exc, CalendarSyncError) else f"同步時發生錯誤：{type(exc).__name__}"
            with _state_lock:
                _state.update(lastRunAt=_now(), lastError=message)
            return {"ok": False, "error": message}
        _sent.update(digest=digest, full_at=now)
        with _state_lock:
            _state.update(lastRunAt=_now(), lastOkAt=_now(), lastError=None, lastSummary=summary, entries=len(entries))
        return {"ok": True, "summary": summary, "entries": len(entries)}


def reset_for_tests() -> None:
    _sent.update(digest=None, full_at=0.0)
    with _state_lock:
        _state.update(lastRunAt=None, lastOkAt=None, lastError=None, lastSummary=None, entries=None)


def _loop() -> None:
    _stop.wait(STARTUP_DELAY_SECONDS)
    last_error = None
    while not _stop.is_set():
        if active():
            result = run_once()
            summary = result.get("summary") or {}
            if result.get("ok") and (summary.get("created") or summary.get("updated") or summary.get("removed")):
                logger.info("行事曆同步：新增 %s、更新 %s、移除 %s 則", summary.get("created", 0), summary.get("updated", 0), summary.get("removed", 0))
            if not result.get("ok") and not result.get("skipped") and result.get("error") != last_error:
                logger.warning("行事曆同步失敗：%s（之後每 %s 秒重試，不再重複記錄）", result.get("error"), config.calendar_sync_interval_seconds)
            last_error = None if result.get("ok") else result.get("error")
        _stop.wait(config.calendar_sync_interval_seconds)


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="edutrack-calendar-sync", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
