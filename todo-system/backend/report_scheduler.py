"""每月自動整理月度摘要：每月 1 日（或之後第一次醒來）把上個月整理成快照。

背景執行緒每隔幾分鐘看一次：上個月還沒有快照、而且上個月真的有歷史紀錄，就整理一份（generated_by＝system）。
服務在 1 日停機也沒關係，之後哪一天醒來都會補上；已經存在的快照（含管理部手動整理的）絕不會被覆蓋。
失敗（資料庫暫時連不上等）只記錄、下一輪再試，不影響看板。
"""

import sys
import threading
from datetime import datetime, timezone

from . import reports
from .config import config

STARTUP_DELAY_SECONDS = 20

_stop = threading.Event()
_thread: threading.Thread | None = None
_run_lock = threading.Lock()
_state_lock = threading.Lock()
_state: dict = {"lastRunAt": None, "lastError": None, "lastGenerated": None}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def status() -> dict:
    with _state_lock:
        snapshot = dict(_state)
    snapshot["enabled"] = config.report_auto_enabled
    if not config.report_auto_enabled:
        snapshot["disabledReason"] = "已用 TODO_REPORT_AUTO_ENABLED 關閉"
    return snapshot


def run_once() -> dict:
    """檢查一輪。已經有一輪在跑、或功能沒開時直接回報，不會重複執行。"""
    if not config.report_auto_enabled:
        return {"ok": False, "skipped": True, "error": status()["disabledReason"]}
    if not _run_lock.acquire(blocking=False):
        return {"ok": False, "skipped": True, "error": "正在整理中"}
    try:
        try:
            generated = reports.auto_generate_previous()
        except Exception as exc:  # 不能讓任何意外弄壞背景執行緒；細節記在 log。
            print(f"[todo] 月度摘要自動整理失敗：{exc!r}", file=sys.stderr, flush=True)
            with _state_lock:
                _state.update({"lastRunAt": _now(), "lastError": "自動整理失敗，詳情請看服務的 log"})
            return {"ok": False, "error": "自動整理失敗，詳情請看服務的 log"}
        with _state_lock:
            _state.update({"lastRunAt": _now(), "lastError": None})
            if generated:
                _state["lastGenerated"] = generated
        if generated:
            print(f"[todo] 已自動整理 {generated} 的月度摘要", file=sys.stderr, flush=True)
        return {"ok": True, "generated": generated}
    finally:
        _run_lock.release()


def _loop() -> None:
    _stop.wait(STARTUP_DELAY_SECONDS)
    while not _stop.is_set():
        run_once()
        _stop.wait(config.report_check_seconds)


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="todo-report-auto", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
