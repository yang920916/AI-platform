"""背景建索引 worker（長文件地基 步驟 1-6）。

工作單位就是「一個還沒完成的 generation」：Phase A 已經把 documents／
chunks 寫進 DB，「哪些 chunk 還沒有 embedding_cache 列」本身就是待辦清單，
所以不需要另外一張 job 表。同步路徑、RESUME 與這個 worker 共用
snapshot_service.complete_generation()，啟用規則只有一份。

待辦有三種（認領規則見 collections_repo.claim_pending_generation）：呼叫端同意
非同步的 deferred 版本；同步推送算向量失敗後停在 indexing 超過一段時間的版本
（呼叫端不會重試，例如 meeting-system 的鏡像）；以及超過重試上限、仍是最新一版
的 failed 版本（慢速重試，等 Ollama 恢復後自己補完）。比最新版舊的一律直接標
成已取代，不浪費 embedding。

多個 worker／多個 process 同時跑是安全的：認領用 FOR UPDATE SKIP LOCKED 加
租約；就算同一個 generation 被兩邊同時處理，embedding_cache 是
ON CONFLICT DO NOTHING、finalize_generation 是冪等的。
"""

import threading
import traceback

from . import collections_repo, database, snapshot_service
from .config import config


def process_one() -> bool:
    """認領並處理一個待辦 generation。回傳是否真的做了事（沒有待辦回
    False，讓呼叫端決定要不要睡一下）。測試可以直接呼叫這個函式。"""
    with database.db() as conn:
        claimed = collections_repo.claim_pending_generation(
            conn, config.index_worker_lease_seconds, config.index_worker_stale_seconds,
        )
    if claimed is None:
        return False

    collection_id, generation = claimed.collection_id, claimed.generation

    with database.db() as conn:
        collection = collections_repo.get_collection_row_by_id(conn, collection_id)
    if collection is None or collection.received_generation > generation:
        # 已經有更新的 generation（native 寫入每次都是完整快照，新的內容涵蓋
        # 舊的）：這一版永遠不會被啟用，不用再花 embedding 的時間。
        with database.db() as conn:
            collections_repo.mark_generation_superseded(conn, collection_id, generation)
        return True

    try:
        snapshot_service.complete_generation(
            collection_id, generation, deadline_seconds=config.index_worker_lease_seconds * 0.8,
        )
    except TimeoutError:
        with database.db() as conn:
            collections_repo.release_generation_lease(conn, collection_id, generation)
    except Exception as exc:
        traceback.print_exc()
        with database.db() as conn:
            collections_repo.record_generation_failure(
                conn, collection_id, generation, f"{type(exc).__name__}: {exc}", config.index_worker_max_attempts,
            )
    return True


class IndexWorker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="rag-index-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                did_work = process_one()
            except Exception:
                traceback.print_exc()
                did_work = False
            if not did_work:
                self._stop.wait(config.index_worker_poll_seconds)
