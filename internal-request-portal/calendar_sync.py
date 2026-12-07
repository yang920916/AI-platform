"""付費 AI 工具申請的使用期間 → 申請人的行事曆（中央 IAM）。

申請通過後（已核准、待開通、使用中），使用期間的開始日與結束日同步到申請人在中央 IAM 的行事曆
（個人備忘錄），工具間首頁的「行程總覽」因此看得到，點下去回到那一筆申請。規則：

  * 只給申請人本人；草稿、審核中、被退回、不核准、已取消、已到期的申請不同步；已結案的只有帳號已交付、
    還沒確認終止使用的才同步（V3：結案＝申請流程完成，帳號照用）。
  * 使用期間的日期是資訊不是待辦，所以日期一過就標成完成（不會變成「已逾期」）。
  * 同一天的開始與結束併成一則。
  * 正本在這裡：使用者在行事曆裡只能看，不能改或刪。

V1「AI審核評估」另外把評估日期、訂閱到期日與供應商取消期限同步給管理部（``request:admin``），
不給申請人或其他人。管理部名單取不到時這一輪整批不送（避免把管理部的項目誤刪），下一輪再試。

做法是「整批對帳」：每次把「希望出現在行事曆的完整清單」送給中央 IAM，由它新增、更新、移除，
所以可以重送、可以中斷後自己補上。背景執行緒每隔一段時間看一次，清單真的不同才送（另外每隔一段
時間無論有沒有變動也送一次）。中央 IAM 連不上只是這一輪失敗、下一輪再試，申請流程完全不受影響。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from datetime import date, datetime, timezone

import ai_evaluations
import ai_tools
import app
import notification_client
import requester_names

logger = logging.getLogger(__name__)

CALENDAR_PATH = "/api/client-calendar-sync"
TITLE_PREFIX = "【AI 工具】"
SYNCED_STATUSES = ("approved", "purchasing", "allocating", "provisioning", "active")
ENABLED = os.getenv("REQUEST_PORTAL_CALENDAR_SYNC_ENABLED", "true").strip().lower() not in ("false", "0", "no", "off")
INTERVAL_SECONDS = max(5, int(os.getenv("REQUEST_PORTAL_CALENDAR_SYNC_INTERVAL_SECONDS", "10")))
FULL_SECONDS = max(60, int(os.getenv("REQUEST_PORTAL_CALENDAR_SYNC_FULL_SECONDS", "600")))
STARTUP_DELAY_SECONDS = 8

_stop = threading.Event()
_thread: threading.Thread | None = None
_run_lock = threading.Lock()
_state_lock = threading.Lock()
_state: dict = {"lastRunAt": None, "lastOkAt": None, "lastError": None, "lastSummary": None, "entries": None}
_sent = {"digest": None, "full_at": 0.0}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def active() -> bool:
    return ENABLED and bool(notification_client.CLIENT_SECRET)


def status() -> dict:
    with _state_lock:
        snapshot = dict(_state)
    snapshot["enabled"] = active()
    snapshot["intervalSeconds"] = INTERVAL_SECONDS
    return snapshot


def desired_entries(today: date | None = None) -> list[dict]:
    """目前「希望出現在行事曆」的完整清單：每份通過的申請 × 每個有日期的使用期間邊界。"""
    today = today or date.today()
    marks = ",".join("?" for _ in SYNCED_STATUSES)
    with app.connect() as db:
        rows = db.execute(
            f"SELECT id, applicant_username, requested_plan, other_plan, start_date, end_date FROM ai_applications "
            f"WHERE status IN ({marks}) OR (status = 'closed' AND activated_on != '' AND service_ended_on = '') ORDER BY id",
            SYNCED_STATUSES,
        ).fetchall()
    entries = []
    with app.connect() as db:
        admin_items = ai_evaluations.calendar_entries(db, today)
    if admin_items:
        admins = requester_names.admin_usernames()
        if admins is None:
            raise RuntimeError("取不到管理部名單（中央 IAM 連不上），評估日期這一輪先不同步")
        for username in admins:
            entries += [{**item, "ref": f"{item['ref']}:{username}", "username": username} for item in admin_items]
    for row in rows:
        username = str(row["applicant_username"] or "").strip().lower()
        if not username:
            continue
        plan = (row["other_plan"] or "其他") if row["requested_plan"] == "other" else ai_tools.label(ai_tools.PLANS, row["requested_plan"])
        by_day: dict[str, list[str]] = {}
        for column, label in (("start_date", "開始"), ("end_date", "結束")):
            try:
                day = date.fromisoformat(str(row[column]))
            except ValueError:
                continue  # 日期格式不對就略過這一端，不讓整批失敗
            by_day.setdefault(day.isoformat(), []).append(label)
        for day_text, labels in by_day.items():
            entries.append(
                {
                    "ref": f"ai-{row['id']}-{day_text}:{username}",
                    "username": username,
                    "title": f"{TITLE_PREFIX}{plan} 使用期間{'、'.join(labels)}",
                    "date": day_text,
                    "done": date.fromisoformat(day_text) < today,
                    "path": f"/?ai={row['id']}",
                }
            )
    return entries


def push(entries: list[dict]) -> dict | None:
    body = {**notification_client._credentials(), "entries": entries}
    return notification_client._post_json(CALENDAR_PATH, body)


def run_once(force: bool = False) -> dict:
    """對帳一次。force=True 不看上次送出的內容，一律整批送。回傳 {ok, skipped?, summary?, error?}。"""
    if not active():
        return {"ok": False, "skipped": True, "error": "未啟用（REQUEST_PORTAL_CALENDAR_SYNC_ENABLED 或 REQUEST_PORTAL_CLIENT_SECRET）"}
    with _run_lock:
        now = time.monotonic()
        try:
            entries = desired_entries()
            digest = hashlib.sha256(json.dumps(entries, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            full_due = force or _sent["digest"] is None or now - _sent["full_at"] >= FULL_SECONDS
            if not full_due and digest == _sent["digest"]:
                return {"ok": True, "skipped": True}
            summary = push(entries)
            if summary is None:
                raise RuntimeError("中央 IAM 沒有接受行事曆同步（連不上或被拒絕）")
        except Exception as exc:  # noqa: BLE001 — 任何失敗都只是這一輪失敗，下一輪再試
            message = str(exc) if isinstance(exc, RuntimeError) else f"同步時發生錯誤：{type(exc).__name__}"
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
                logger.warning("行事曆同步失敗：%s（之後每 %s 秒重試，不再重複記錄）", result.get("error"), INTERVAL_SECONDS)
            last_error = None if result.get("ok") else result.get("error")
        _stop.wait(INTERVAL_SECONDS)


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="request-portal-calendar-sync", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
