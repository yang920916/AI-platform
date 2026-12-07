"""每日自動學習的排程（背景執行緒）：每天到了設定的時間（預設 18:00，台灣時間）就開始一次學習；失敗會隔幾分鐘重試（同一天最多幾次），
仍失敗也沒關係——下一次學習從上次成功的地方接著學，隔天會把前一天一併補上。順便把先前推送不成功的條目補送到 RAG。

預設是關的：要先做過「初次學習」、到 RAG 確認內容與權限都正確，才能開啟。沒設定 LLM 或沒打開開關時什麼都不做。
"""

import sys
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import knowledge_store as store
from . import learning_jobs, rag_client
from .config import config

_stop = threading.Event()
_thread: threading.Thread | None = None
RAG_RETRY_MINUTES = 5


def run_time_today(now: datetime, run_time: str) -> datetime:
    local = now.astimezone(ZoneInfo(config.history_timezone))
    hour, minute = (int(part) for part in run_time.split(":"))
    return local.replace(hour=hour, minute=minute, second=0, microsecond=0)


def next_run_at(now: datetime, run_time: str) -> datetime:
    due = run_time_today(now, run_time)
    return due if now.astimezone(ZoneInfo(config.history_timezone)) < due else due + timedelta(days=1)


def tick(now: datetime | None = None) -> str:
    """看一次要不要開始今天的學習／補送。回傳這次做了什麼（測試與記錄用）：started／retry／waiting／idle／rag。"""
    now = now or datetime.now(timezone.utc)
    settings = store.get_settings()
    outcome = "idle"
    if settings["enabled"] and config.llm_configured:
        due = run_time_today(now, settings["runTime"])
        if now.astimezone(due.tzinfo) >= due:
            attempts = store.day_attempts(due)
            if attempts["finished"]:
                outcome = "idle"
            elif attempts["attempts"] >= config.learning_max_attempts_per_day:
                outcome = "idle"
            elif attempts["last_at"] and now - attempts["last_at"] < timedelta(minutes=config.learning_retry_minutes):
                outcome = "waiting"
            elif store.active_run():
                outcome = "waiting"
            else:
                learning_jobs.start("daily", "schedule")
                return "retry" if attempts["attempts"] else "started"
    state = store.rag_state()
    if state["pending"] and config.rag_active and not store.active_run():
        last = state["lastPushAt"]
        if last is None or now - datetime.fromisoformat(last) >= timedelta(minutes=RAG_RETRY_MINUTES):
            rag_client.push_now()
            return "rag"
    return outcome


def _loop() -> None:
    while not _stop.is_set():
        try:
            tick()
        except Exception as exc:  # 排程的任何意外都不能讓執行緒停掉
            print(f"[todo] 學習排程發生錯誤：{exc!r}", file=sys.stderr, flush=True)
        _stop.wait(config.learning_check_seconds)


def start() -> None:
    global _thread
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="todo-learning-scheduler", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
