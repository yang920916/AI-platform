"""背景維護工作：每天的站內提醒、清除超過一年的操作紀錄。

服務啟動時開一條背景執行緒，每分鐘看一次：
  * 每日提醒（reminders/runner.py）：到了提醒時間就送，送不出去會重試。
  * 每 6 小時清除一次超過一年的操作紀錄，以及 90 天前的提醒執行紀錄。
用資料庫的諮詢鎖／唯一鍵避免多個實例重複做同一件事；任何一項失敗只記 log，不影響服務。
"""

import sys
import threading
import time

from . import audit_log
from .database import cursor, transaction
from .reminders import runner

TICK_SECONDS = 60
PURGE_INTERVAL_SECONDS = 6 * 3600
REMINDER_HISTORY_DAYS = 90
_LOCK_KEY = "mk_dashboard_maintenance"

_stop = threading.Event()
_thread: threading.Thread | None = None


def run_once() -> int | None:
    """清除超過一年的操作紀錄與過期的提醒執行紀錄。別的實例正在做時回傳 None；否則回傳清除的操作紀錄筆數。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS got", (_LOCK_KEY,))
        if not cur.fetchone()["got"]:
            return None
        removed = audit_log.purge(cur)
        cur.execute("DELETE FROM reminder_runs WHERE run_date < current_date - %s::integer", (REMINDER_HISTORY_DAYS,))
        return removed


def _log(message: str) -> None:
    print(f"[mk-dashboard] {message}", file=sys.stderr, flush=True)


def _loop() -> None:
    last_purge = 0.0
    while not _stop.is_set():
        if time.monotonic() - last_purge >= PURGE_INTERVAL_SECONDS:
            try:
                removed = run_once()
                if removed:
                    _log(f"已清除 {removed} 筆超過一年的操作紀錄")
            except Exception as exc:
                _log(f"清除舊紀錄失敗：{exc}")
            last_purge = time.monotonic()
        try:
            state = runner.tick()
            if state.startswith("sent:") and state != "sent:0":
                _log(f"每日提醒：本輪送出 {state.split(':')[1]} 則")
        except Exception as exc:  # 提醒失敗不能影響服務；下一分鐘再試。
            _log(f"每日提醒執行失敗：{exc}")
        _stop.wait(TICK_SECONDS)


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="mk-dashboard-maintenance", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
