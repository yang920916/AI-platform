"""卡片到期日 → 成員的行事曆（中央 IAM）。

卡片設了到期日，就在成員的行事曆長出一則個人備忘錄；工具間首頁的「今日事項」小工具與「行程總覽」因此看得到，
到期當天與逾期後也會依中央 IAM 既有的規則在通知中心提醒。規則：

  * 誰收到：卡片成員；沒有成員的卡片，給「最後設定這個日期的人」（系統自動設的不算）。
  * 完成的卡片：備忘錄標成完成（不再出現在今日事項）；取消完成就回到進行中。
  * 日期清掉、卡片刪除、成員移除：對應的備忘錄一併移除。
  * 僅管理部看得到的看板：只給有 TODO:admin 的成員，一般同仁的行事曆不會出現這些卡片的標題。
  * 正本在這裡：使用者在行事曆裡只能看，不能改或刪。

做法是「整批對帳」：每次把「希望出現在行事曆的完整清單」送給中央 IAM，由它新增、更新、移除，
所以可以重送、可以中斷後自己補上。背景執行緒每隔幾秒檢查看板修訂號，有變動且清單真的不同才送。
中央 IAM 連不上只是這一輪失敗、下一輪再試，看板完全不受影響（NEW_SUBSYSTEM_GUIDE.md §5）。
"""

import hashlib
import json
import sys
import threading
import time
from datetime import datetime, timezone

import httpx

from . import iam_directory
from .changes.card_dates import kind_name
from .config import config
from .database import cursor, transaction
from . import tx
from .tx import current_revision

CALENDAR_PATH = "/api/client-calendar-sync"
TITLE_PREFIX = "【TODO】"
STARTUP_DELAY_SECONDS = 8
# 看板有人改了就提早對帳（見 tx.changed），稍等這麼久把連續的幾筆修改併成一輪。
CHANGE_SETTLE_SECONDS = 2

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


def status() -> dict:
    with _state_lock:
        snapshot = dict(_state)
    snapshot["enabled"] = config.calendar_sync_active
    snapshot["intervalSeconds"] = config.calendar_sync_interval_seconds
    if not config.calendar_sync_enabled:
        snapshot["disabledReason"] = "已用 TODO_CALENDAR_SYNC_ENABLED 關閉"
    elif not config.oauth_client_secret:
        snapshot["disabledReason"] = "尚未設定 TODO_IAM_CLIENT_SECRET"
    return snapshot


def desired_entries() -> list[dict]:
    """目前「希望出現在行事曆」的完整清單：每張有日期的卡片（到期日，以及階段截止、開會、訪談、其他）× 每位收件人，一個日期一筆。

    到期日的 ref 還是「card-<卡片>:<帳號>」（V6 之前建立的行事曆項目不會重複也不會消失）；其他日期是「card-<卡片>:d<日期編號>:<帳號>」，
    標題寫明種類與備註，例如「【TODO】【開會】新系統驗收（與客戶 A）」。卡片完成時所有日期都標成完成；階段截止勾了「已達成」也標成完成。"""
    with transaction() as conn, cursor(conn) as cur:
        cur.execute(
            "SELECT c.id, c.title, c.due_date, c.done, b.id AS board_id, b.visibility, "
            "       COALESCE(array_agg(m.username ORDER BY m.username) FILTER (WHERE m.username IS NOT NULL), '{}') AS members "
            "FROM cards c JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id "
            "LEFT JOIN card_members m ON m.card_id = c.id "
            "WHERE c.due_date IS NOT NULL OR EXISTS (SELECT 1 FROM card_dates d WHERE d.card_id = c.id) GROUP BY c.id, b.id ORDER BY c.id"
        )
        cards = [dict(row) for row in cur.fetchall()]
        card_ids = [card["id"] for card in cards]
        cur.execute(
            "SELECT id, card_id, kind, label, on_date, note, achieved_at IS NOT NULL AS achieved FROM card_dates WHERE card_id = ANY(%s) ORDER BY card_id, id",
            (card_ids,),
        )
        dates_by_card: dict[int, list[dict]] = {}
        for row in cur.fetchall():
            dates_by_card.setdefault(row["card_id"], []).append(dict(row))
        memberless = [card["id"] for card in cards if not card["members"]]
        setters: dict[int, str] = {}
        if memberless:
            cur.execute(
                "SELECT DISTINCT ON (card_id) card_id, actor_username FROM activities "
                "WHERE kind IN ('due_changed', 'date_added', 'date_changed') AND card_id = ANY(%s) ORDER BY card_id, id DESC",
                (memberless,),
            )
            setters = {row["card_id"]: row["actor_username"] for row in cur.fetchall() if row["actor_username"] != "system"}

    admins = {user["username"] for user in iam_directory.known_users() if user["isAdmin"]}
    entries = []
    for card in cards:
        recipients = [name.lower() for name in card["members"]] or ([setters[card["id"]].lower()] if card["id"] in setters else [])
        if card["visibility"] == "admin":
            # 僅管理部看得到的看板：一般同仁的行事曆不能出現它的卡片標題。（人員清單暫時取不到時一律不送，寧可少不可外洩。）
            recipients = [name for name in recipients if name in admins]
        path = f"/?board={card['board_id']}&card={card['id']}"
        for username in recipients:
            if card["due_date"]:
                entries.append(
                    {
                        "ref": f"card-{card['id']}:{username}",
                        "username": username,
                        "title": TITLE_PREFIX + card["title"],
                        "date": card["due_date"].isoformat(),
                        "done": bool(card["done"]),
                        "path": path,
                    }
                )
            for item in dates_by_card.get(card["id"], []):
                name = kind_name(item["kind"], item["label"])
                entries.append(
                    {
                        "ref": f"card-{card['id']}:d{item['id']}:{username}",
                        "username": username,
                        "title": f"{TITLE_PREFIX}【{name}】{card['title']}" + (f"（{item['note']}）" if item["note"] else ""),
                        "date": item["on_date"].isoformat(),
                        "done": bool(card["done"] or item["achieved"]),
                        "path": path,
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
    """對帳一次。force=True 不看修訂號與上次送出的內容，一律整批送。回傳 {ok, skipped?, summary?, error?}。"""
    if not config.calendar_sync_active:
        return {"ok": False, "skipped": True, "error": status().get("disabledReason", "未啟用")}
    with _run_lock:
        now = time.monotonic()
        revision = current_revision()  # 先讀修訂號再讀資料：讀的當下又有人改，下一輪會再對帳，不會漏
        full_due = force or _sent["digest"] is None or now - _sent["full_at"] >= config.calendar_sync_full_seconds
        if not full_due and revision == _sent["revision"]:
            return {"ok": True, "skipped": True}
        try:
            entries = desired_entries()
            digest = hashlib.sha256(json.dumps(entries, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if not full_due and digest == _sent["digest"]:
                _sent["revision"] = revision
                return {"ok": True, "skipped": True}
            summary = push(entries)
        except Exception as exc:  # noqa: BLE001 — 任何失敗都只是這一輪失敗，下一輪再試
            message = str(exc) if isinstance(exc, CalendarSyncError) else f"同步時發生錯誤：{type(exc).__name__}"
            with _state_lock:
                _state.update(lastRunAt=_now(), lastError=message)
            return {"ok": False, "error": message}
        _sent.update(revision=revision, digest=digest, full_at=now)
        with _state_lock:
            _state.update(lastRunAt=_now(), lastOkAt=_now(), lastError=None, lastSummary=summary, entries=len(entries))
        return {"ok": True, "summary": summary, "entries": len(entries)}


def reset_for_tests() -> None:
    _sent.update(revision=None, digest=None, full_at=0.0)
    with _state_lock:
        _state.update(lastRunAt=None, lastOkAt=None, lastError=None, lastSummary=None, entries=None)


def _log(message: str) -> None:
    print(f"[todo] {message}", file=sys.stderr, flush=True)


def _wait_for_next_round() -> None:
    """平常每 calendar_sync_interval_seconds 秒一輪；看板有人改了就提早，並稍等一下把連續的修改併成一輪。
    先清掉旗標再去對帳：對帳進行中又有人改，旗標會留著，下一輪立刻再對。"""
    woken = tx.changed.wait(config.calendar_sync_interval_seconds)
    if woken and not _stop.is_set():
        _stop.wait(CHANGE_SETTLE_SECONDS)
    tx.changed.clear()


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
        _thread = threading.Thread(target=_loop, name="todo-calendar-sync", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
    tx.changed.set()  # 叫醒正在等下一輪的迴圈，讓它馬上看到停止旗標
