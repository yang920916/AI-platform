"""任務截止日、專案日期、專案行程 → 相關成員的行事曆（中央 IAM）。

行銷課平台裡「有日期的內容」同步到成員在中央 IAM 的行事曆（個人備忘錄），工具間首頁的「行程總覽」
因此看得到，點下去回到這裡的那一筆。規則：

  * 任務截止日：給任務負責人與專案負責人。任務完成了，備忘錄標成完成。
  * 專案的開始日、結束日、交付日：給專案負責人，以及在這個專案有任務的負責人。同一天的幾個日期併成一則
    （例如「結束、交付」）。
  * 專案行程（每日行程與事件）：同上。時間寫在標題前面（備忘錄只有日期）。
  * 專案日期與行程只是「資訊」不是待辦，所以日期一過就標成完成（不會變成「已逾期」，也不用有人去按完成）。
  * 不是待辦就不重複提醒：中央 IAM 對這個系統的項目不發到期提醒（任務到期已經有每日提醒）。
  * 正本在這裡：使用者在行事曆裡只能看，不能改或刪。

做法是「整批對帳」：每次把「希望出現在行事曆的完整清單」送給中央 IAM，由它新增、更新、移除，
所以可以重送、可以中斷後自己補上。背景執行緒每隔幾秒檢查修訂號，有變動且清單真的不同才送。
中央 IAM 連不上只是這一輪失敗、下一輪再試，專案與任務完全不受影響（NEW_SUBSYSTEM_GUIDE.md §5）。
"""

import hashlib
import json
import sys
import threading
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import httpx

from . import revision
from .config import config
from .database import cursor, transaction

CALENDAR_PATH = "/api/client-calendar-sync"
TITLE_PREFIX = "【行銷】"
STARTUP_DELAY_SECONDS = 8
# 資料有人改了就提早對帳（見 revision.changed），稍等這麼久讓那筆交易提交、並把連續的修改併成一輪。
CHANGE_SETTLE_SECONDS = 2
DATE_LABELS = (("start_date", "開始"), ("end_date", "結束"), ("delivery_date", "交付"))

_stop = threading.Event()
_thread: threading.Thread | None = None
_run_lock = threading.Lock()
_state_lock = threading.Lock()
_state: dict = {"lastRunAt": None, "lastOkAt": None, "lastError": None, "lastSummary": None, "entries": None}
_sent = {"revision": None, "digest": None, "full_at": 0.0}


class CalendarSyncError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> date:
    return datetime.now(ZoneInfo(config.timezone)).date()


def status() -> dict:
    with _state_lock:
        snapshot = dict(_state)
    snapshot["enabled"] = config.calendar_sync_active
    snapshot["intervalSeconds"] = config.calendar_sync_interval_seconds
    if not config.calendar_sync_enabled:
        snapshot["disabledReason"] = "已用 MK_DASHBOARD_CALENDAR_SYNC_ENABLED 關閉"
    elif not config.oauth_client_secret:
        snapshot["disabledReason"] = "尚未設定 MK_DASHBOARD_IAM_CLIENT_SECRET"
    return snapshot


def desired_entries(today: date | None = None) -> list[dict]:
    """目前「希望出現在行事曆」的完整清單：每個有日期的項目 × 每位收件人一筆。"""
    today = today or _today()
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT pr.id, pr.name, pr.start_date, pr.end_date, pr.delivery_date, po.username AS owner_username "
            "FROM projects pr LEFT JOIN people po ON po.id = pr.owner_person_id ORDER BY pr.seq"
        )
        projects = [dict(row) for row in cur.fetchall()]
        cur.execute(
            "SELECT t.id, t.project_id, t.title, t.status, t.due_date, oo.username AS owner_username "
            "FROM tasks t LEFT JOIN people oo ON oo.id = t.owner_person_id ORDER BY t.seq"
        )
        tasks = [dict(row) for row in cur.fetchall()]
        cur.execute("SELECT id, project_id, event_date, event_time, title FROM project_agenda ORDER BY seq")
        agenda = [dict(row) for row in cur.fetchall()]

    by_project = {str(project["id"]): project for project in projects}
    involved: dict[str, set[str]] = {}  # 專案 → 專案負責人與有任務的負責人
    for project in projects:
        involved[str(project["id"])] = {project["owner_username"]} - {None}
    for task in tasks:
        if task["owner_username"]:
            involved[str(task["project_id"])].add(task["owner_username"])

    entries: list[dict] = []

    def add(ref: str, usernames, title: str, day: date, done: bool, path: str) -> None:
        for username in sorted(usernames):
            entries.append(
                {"ref": f"{ref}:{username}", "username": username.lower(), "title": TITLE_PREFIX + title,
                 "date": day.isoformat(), "done": done, "path": path}
            )

    for task in tasks:
        if task["due_date"] is None:
            continue
        project = by_project[str(task["project_id"])]
        recipients = ({task["owner_username"], project["owner_username"]}) - {None}
        add(f"task-{task['id']}", recipients, f"{task['title']}（{project['name']}）", task["due_date"],
            task["status"] == "done", f"/?task={task['id']}")

    for project in projects:
        project_id = str(project["id"])
        by_day: dict[date, list[str]] = {}
        for column, label in DATE_LABELS:
            if project[column] is not None:
                by_day.setdefault(project[column], []).append(label)
        for day, labels in by_day.items():
            add(f"project-{project_id}-{day.isoformat()}", involved[project_id], f"{project['name']} {'、'.join(labels)}",
                day, day < today, f"/#/projects?d=project:{project_id}")

    for item in agenda:
        project = by_project[str(item["project_id"])]
        when = f"{item['event_time']} " if item["event_time"] else ""
        add(f"agenda-{item['id']}", involved[str(item["project_id"])], f"{when}{item['title']}（{project['name']}）",
            item["event_date"], item["event_date"] < today, f"/#/projects?d=project:{item['project_id']}")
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


def _current_revision() -> int:
    with transaction() as conn:
        return revision.current(cursor(conn))


def run_once(force: bool = False) -> dict:
    """對帳一次。force=True 不看修訂號與上次送出的內容，一律整批送。回傳 {ok, skipped?, summary?, error?}。"""
    if not config.calendar_sync_active:
        return {"ok": False, "skipped": True, "error": status().get("disabledReason", "未啟用")}
    with _run_lock:
        now = time.monotonic()
        current = _current_revision()  # 先讀修訂號再讀資料：讀的當下又有人改，下一輪會再對帳，不會漏
        full_due = force or _sent["digest"] is None or now - _sent["full_at"] >= config.calendar_sync_full_seconds
        if not full_due and current == _sent["revision"]:
            return {"ok": True, "skipped": True}
        try:
            entries = desired_entries()
            digest = hashlib.sha256(json.dumps(entries, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if not full_due and digest == _sent["digest"]:
                _sent["revision"] = current
                return {"ok": True, "skipped": True}
            summary = push(entries)
        except Exception as exc:  # noqa: BLE001 — 任何失敗都只是這一輪失敗，下一輪再試
            message = str(exc) if isinstance(exc, CalendarSyncError) else f"同步時發生錯誤：{type(exc).__name__}"
            with _state_lock:
                _state.update(lastRunAt=_now(), lastError=message)
            return {"ok": False, "error": message}
        _sent.update(revision=current, digest=digest, full_at=now)
        with _state_lock:
            _state.update(lastRunAt=_now(), lastOkAt=_now(), lastError=None, lastSummary=summary, entries=len(entries))
        return {"ok": True, "summary": summary, "entries": len(entries)}


def reset_for_tests() -> None:
    _sent.update(revision=None, digest=None, full_at=0.0)
    with _state_lock:
        _state.update(lastRunAt=None, lastOkAt=None, lastError=None, lastSummary=None, entries=None)


def _log(message: str) -> None:
    print(f"[mk-dashboard] {message}", file=sys.stderr, flush=True)


def _wait_for_next_round() -> None:
    """平常每 calendar_sync_interval_seconds 秒一輪；資料有人改了就提早，並稍等一下再對帳。
    先清掉旗標再去對帳：對帳進行中又有人改，旗標會留著，下一輪立刻再對。"""
    woken = revision.changed.wait(config.calendar_sync_interval_seconds)
    if woken and not _stop.is_set():
        _stop.wait(CHANGE_SETTLE_SECONDS)
    revision.changed.clear()


def _loop() -> None:
    _stop.wait(STARTUP_DELAY_SECONDS)
    last_error = None
    while not _stop.is_set():
        if config.calendar_sync_active:
            result = run_once()
            summary = result.get("summary") or {}
            if result.get("ok") and (summary.get("created") or summary.get("updated") or summary.get("removed")):
                _log(f"行事曆同步：新增 {summary.get('created', 0)}、更新 {summary.get('updated', 0)}、移除 {summary.get('removed', 0)} 則")
            if not result.get("ok") and not result.get("skipped") and result.get("error") != last_error:
                _log(f"行事曆同步失敗：{result.get('error')}（之後每 {config.calendar_sync_interval_seconds} 秒重試，不再重複記錄）")
            last_error = None if result.get("ok") else result.get("error")
        _wait_for_next_round()


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="mk-dashboard-calendar-sync", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
    revision.changed.set()  # 叫醒正在等下一輪的迴圈，讓它馬上看到停止旗標
