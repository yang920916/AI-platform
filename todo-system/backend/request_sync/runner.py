"""需求提報同步：把「待排程」與「已列入排程」的需求自動變成「需求提報系統」列表裡的卡片。

背景執行緒每隔一段時間（預設 60 秒）抓一次，管理部也可以在畫面上按「立即同步」。
規則（比照「自動修改只在確定時做，而且每個自動修改都看得到」的原則）：

  * 需求狀態是「待排程」或「已列入排程」且還沒有卡片 → 建立卡片，並在活動紀錄寫「系統自動建立」。
    （待排程→已列入排程只是更新卡片上的處理狀態，不會重複建卡。）
  * 已經有卡片 → 只更新「需求資訊」唯讀快照（需求內容、往來回覆、附件清單），
    不碰管理部自己寫的標題、描述、待辦清單、留言；有變動時在活動紀錄寫下變了什麼。
  * 需求後來離開這兩個狀態（例如改成暫緩）→ 卡片留著，快照裡的處理狀態會更新並在卡片上提醒，
    絕不自動刪除或搬動管理部的卡片。
  * 管理部刪掉自動建立的卡片後，不會被長回來（記在 source_dismissals），直到該需求離開「待排程」與「已列入排程」。

連不上需求提報系統只會讓這一輪同步失敗並記錄原因，看板其他功能完全不受影響。
"""

import sys
import threading
import time
from datetime import datetime, timezone

from psycopg2.extras import Json

from ..config import config
from ..database import cursor, transaction
from ..tx import SYSTEM_ACTOR, bump_revision, log_activity, write_tx
from . import client, mapper
from .client import SyncError

SYSTEM_KEY = "request-portal"
STARTUP_DELAY_SECONDS = 5

_stop = threading.Event()
_thread: threading.Thread | None = None
_run_lock = threading.Lock()
_state_lock = threading.Lock()
_state: dict = {"lastRunAt": None, "lastOkAt": None, "lastError": None, "lastSummary": None}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def status() -> dict:
    with _state_lock:
        snapshot = dict(_state)
    snapshot["enabled"] = config.request_sync_active
    snapshot["intervalSeconds"] = config.request_sync_interval_seconds
    if not config.request_sync_enabled:
        snapshot["disabledReason"] = "已用 TODO_REQUEST_SYNC_ENABLED 關閉"
    elif not config.request_sync_key:
        snapshot["disabledReason"] = "尚未設定 TODO_REQUEST_SYNC_KEY（或金鑰太短、還是範本的佔位字串）"
    return snapshot


def _record(ok: bool, summary: dict | None = None, error: str | None = None) -> None:
    with _state_lock:
        _state["lastRunAt"] = _now()
        if ok:
            _state["lastOkAt"] = _state["lastRunAt"]
            _state["lastError"] = None
            _state["lastSummary"] = summary
        else:
            _state["lastError"] = error


def _known_refs() -> list[str]:
    """已經有卡片、或管理部刪掉過卡片的需求編號：即使狀態變了也要抓回來更新／清除。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT source_ref FROM cards WHERE source = 'request' "
            "UNION SELECT source_ref FROM source_dismissals WHERE source = 'request'"
        )
        return [row["source_ref"] for row in cur.fetchall()]


def apply_items(items: list[dict]) -> dict:
    """把需求資料套用到看板（一個交易）；回傳 {created, updated, cleared}。"""
    summary = {"created": 0, "updated": 0, "cleared": 0}
    with write_tx(bump=False) as cur:
        cur.execute("SELECT id FROM lists WHERE system_key = %s", (SYSTEM_KEY,))
        target = cur.fetchone()
        if not target:
            raise SyncError("找不到「需求提報系統」列表")
        changed = False
        for raw in items:
            snapshot = mapper.to_snapshot(raw) if isinstance(raw, dict) else None
            if snapshot is None:
                continue
            ref = snapshot["requestNo"]
            scheduled = snapshot["status"] in mapper.SYNCED_STATUSES
            cur.execute("SELECT id, source_data FROM cards WHERE source = 'request' AND source_ref = %s", (ref,))
            card = cur.fetchone()
            if card:
                if card["source_data"] != snapshot:
                    changes = mapper.describe_changes(card["source_data"] or {}, snapshot)
                    cur.execute(
                        "UPDATE cards SET source_data = %s, source_synced_at = now(), updated_at = now() WHERE id = %s",
                        (Json(snapshot), card["id"]),
                    )
                    log_activity(cur, card["id"], SYSTEM_ACTOR, "source_updated", "系統自動更新需求資訊：" + "、".join(changes))
                    summary["updated"] += 1
                    changed = True
                continue
            cur.execute("SELECT 1 FROM source_dismissals WHERE source = 'request' AND source_ref = %s", (ref,))
            if cur.fetchone():
                if not scheduled:
                    cur.execute("DELETE FROM source_dismissals WHERE source = 'request' AND source_ref = %s", (ref,))
                    summary["cleared"] += 1
                continue
            if not scheduled:
                continue
            cur.execute("SELECT COALESCE(max(position) + 1, 0) AS next FROM cards WHERE list_id = %s", (target["id"],))
            position = cur.fetchone()["next"]
            cur.execute(
                "INSERT INTO cards (list_id, position, title, source, source_ref, source_data, source_synced_at, created_by) "
                "VALUES (%s, %s, %s, 'request', %s, %s, now(), %s) RETURNING id",
                (target["id"], position, snapshot["title"], ref, Json(snapshot), SYSTEM_ACTOR["username"]),
            )
            log_activity(
                cur, cur.fetchone()["id"], SYSTEM_ACTOR, "source_created",
                f"系統自動從需求提報系統建立這張卡片（{ref} 狀態為「{snapshot['status']}」）",
            )
            summary["created"] += 1
            changed = True
        if changed:
            bump_revision(cur)
    return summary


def run_once() -> dict:
    """同步一輪。已經有一輪在跑、或功能沒開時直接回報，不會重複執行。"""
    if not config.request_sync_active:
        return {"ok": False, "skipped": True, "error": status().get("disabledReason", "同步未啟用")}
    if not _run_lock.acquire(blocking=False):
        return {"ok": False, "skipped": True, "error": "同步正在進行中"}
    try:
        try:
            items = client.fetch_requests(_known_refs())
            summary = apply_items(items)
        except SyncError as exc:
            _record(False, error=str(exc))
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # 不能讓任何意外把背景執行緒或請求弄壞；細節記在 log。
            _log(f"同步時發生未預期的錯誤：{exc!r}")
            _record(False, error="同步時發生未預期的錯誤，詳情請看服務的 log")
            return {"ok": False, "error": "同步時發生未預期的錯誤，詳情請看服務的 log"}
        _record(True, summary=summary)
        return {"ok": True, **summary}
    finally:
        _run_lock.release()


def _log(message: str) -> None:
    print(f"[todo] {message}", file=sys.stderr, flush=True)


def _loop() -> None:
    _stop.wait(STARTUP_DELAY_SECONDS)
    while not _stop.is_set():
        if config.request_sync_active:
            result = run_once()
            if result.get("ok") and (result.get("created") or result.get("updated")):
                _log(f"需求提報同步：新增 {result['created']} 張、更新 {result['updated']} 張卡片")
            elif not result.get("ok") and not result.get("skipped"):
                _log(f"需求提報同步失敗：{result.get('error')}")
        _stop.wait(config.request_sync_interval_seconds)


def start() -> None:
    global _thread
    if _thread is None or not _thread.is_alive():
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="todo-request-sync", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
