"""建議問題的背景 worker（跟 index_worker 同樣是一條 daemon thread，由 main.py 的 lifespan 啟動）。

跟建索引完全獨立：建索引不等它、它壞了也不影響建索引或查詢。一輪沒事做就睡 suggest_poll_seconds；
AI 或向量服務沒回應就睡 suggest_backoff_seconds（見 suggestions.process_batch）。沒設好 AI 連線
（RAG_SUGGEST_LLM_URL／_API_KEY／RAG_SUGGEST_MODEL）時每輪都是 idle，什麼都不做。"""

import threading
import traceback

from . import suggestions
from .config import config


class SuggestWorker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="rag-suggest-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                outcome = suggestions.process_batch()
            except Exception:
                traceback.print_exc()
                outcome = "unavailable"
            if outcome == "worked":
                self._stop.wait(1)  # 還有文件就接著做，只留一點空檔給別的工作
            elif outcome == "unavailable":
                self._stop.wait(config.suggest_backoff_seconds)
            else:
                self._stop.wait(config.suggest_poll_seconds)
