import logging
import threading

from . import conversation_store, submission_store, suggestion_store
from .config import config

log = logging.getLogger("assistant.retention")
INITIAL_DELAY_SECONDS = 5
CHECK_SECONDS = 60 * 60


def run_once() -> int | None:
    """失敗只記不含內容的例外資訊，不影響回答或健康檢查。"""
    try:
        deleted = conversation_store.purge_expired_conversations(config.retention_days)
    except Exception:
        log.exception("conversation retention cleanup failed")
        deleted = None
    # 助理代送的送出紀錄保留得比對話久（預設一年）；TODO 上的卡片不受影響。
    try:
        submission_store.purge_expired(config.submission_retention_days)
    except Exception:
        log.exception("submission retention cleanup failed")
    # 建議問題的點擊計數（沒有人、沒有文字）只留近三個月，排序也只看最近一個月。
    try:
        suggestion_store.purge_expired()
    except Exception:
        log.exception("suggestion click cleanup failed")
    return deleted


class Scheduler:
    def __init__(self, initial_delay: float = INITIAL_DELAY_SECONDS, interval: float = CHECK_SECONDS):
        self.initial_delay = initial_delay
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="assistant-retention", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        if self._stop.wait(self.initial_delay):
            return
        while not self._stop.is_set():
            run_once()
            if self._stop.wait(self.interval):
                return

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5)
