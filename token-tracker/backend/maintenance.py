"""背景工作：定期對名單、久未回報提醒、稽核紀錄清理。

三件事都是「盡力而為」：任何一件失敗只記一行日誌、下一輪再試，絕不影響額度查看與回報
（NEW_SUBSYSTEM_GUIDE.md §5）。每一件都是獨立的函式，測試直接呼叫，不用等執行緒。
"""

import sys
import threading
import time

from . import accounts as account_store
from . import alerts, audit_log, database, history, iam_directory
from .config import config
from .database import cursor

_stop = threading.Event()
_thread: threading.Thread | None = None
_last_sync = 0.0
_last_purge = 0.0


def _log(message: str) -> None:
    print(f"[token-tracker] {message}", file=sys.stderr, flush=True)


def sync_access() -> dict:
    """失去 quota:user／quota:admin 的成員，連結與額度資料一併清除，並留下紀錄（企劃書 3.7）。

    保護：名單是空的就不動——可能是中央 IAM 暫時回了不完整的資料，不能因此把所有人的連結清掉。"""
    try:
        holders = iam_directory.list_role_holders()
    except iam_directory.DirectoryUnavailable as exc:
        return {"skipped": str(exc), "revoked": 0}
    owners = [row["owner_username"] for row in database.fetch_all("SELECT DISTINCT owner_username FROM accounts")]
    if not holders and owners:
        _log("中央 IAM 回傳的名單是空的，為避免誤刪，這一輪不清除任何連結。")
        return {"skipped": "名單是空的", "revoked": 0}
    revoked = 0
    with database.transaction() as conn, cursor(conn) as cur:
        for owner in owners:
            if owner in holders:
                if holders[owner]["name"]:
                    cur.execute("UPDATE accounts SET owner_name = %s WHERE owner_username = %s AND owner_name <> %s", (holders[owner]["name"][:100], owner, holders[owner]["name"][:100]))
                continue
            revoked += account_store.delete_all_for_owner(cur, owner, "system", "access_revoked", "成員已不具備額度監控的使用權限，連結與額度資料已自動清除")
    return {"skipped": "", "revoked": revoked}


def alert_silent_accounts() -> int:
    """超過 silent_alert_hours 沒有收到回報，通知使用者一次（恢復回報後才會再通知）。"""
    rows = database.fetch_all(
        """SELECT a.id, a.owner_username, a.provider, a.display_name, s.last_ok_at
           FROM accounts a JOIN snapshots s ON s.account_id = a.id
           WHERE s.reported_at < now() - make_interval(hours => %s) AND NOT s.problem_alerted""",
        (config.silent_alert_hours,),
    )
    planned = [
        alerts.problem_alert(row, "silent", "請確認那台電腦的回報程式仍在執行（電腦關機或換新電腦時，需要重新執行）。", int(row["last_ok_at"].timestamp()) if row["last_ok_at"] else 0)
        for row in rows
    ]
    alerts.deliver(planned)
    return len(planned)


def alert_stuck_accounts() -> int:
    """回報程式有在回報，但超過 silent_alert_hours 一直讀不到額度（登入閒置到期沒恢復、持續被限流…）：通知使用者一次。
    閒置自然到期（renewable）不會立刻通知，就是靠這裡：24 小時內自己恢復就不打擾，沒恢復才通知重新使用。"""
    rows = database.fetch_all(
        """SELECT a.id, a.owner_username, a.provider, a.display_name, s.last_ok_at, s.report_message
           FROM accounts a JOIN snapshots s ON s.account_id = a.id
           WHERE s.report_status <> 'ok' AND NOT s.problem_alerted
             AND coalesce(s.last_ok_at, a.created_at) < now() - make_interval(hours => %s)""",
        (config.silent_alert_hours,),
    )
    planned = [alerts.problem_alert(row, "stuck", row["report_message"] or "", int(row["last_ok_at"].timestamp()) if row["last_ok_at"] else 0) for row in rows]
    alerts.deliver(planned)
    return len(planned)


def purge_audit() -> int:
    return audit_log.purge_old()


def run_once(now: float | None = None) -> None:
    """一輪背景工作；各件獨立 try，一件壞了不影響其他件。"""
    global _last_sync, _last_purge
    now = time.time() if now is None else now
    try:
        history.close_ended_periods(now)  # 重設時間到了、卻沒有新回報：補存上一個週期（標示推估）
    except Exception as exc:
        _log(f"補存歷史失敗：{type(exc).__name__}")
    try:
        alert_silent_accounts()
        alert_stuck_accounts()
    except Exception as exc:
        _log(f"久未回報檢查失敗：{type(exc).__name__}")
    if now - _last_sync >= config.directory_sync_minutes * 60:
        _last_sync = now
        try:
            result = sync_access()
            if result["revoked"]:
                _log(f"已清除 {result['revoked']} 個失去權限成員的連結。")
        except Exception as exc:
            _log(f"對名單失敗：{type(exc).__name__}")
    if now - _last_purge >= 86400:
        _last_purge = now
        try:
            purge_audit()
        except Exception as exc:
            _log(f"清理稽核紀錄失敗：{type(exc).__name__}")
        try:
            history.purge_old(now)
        except Exception as exc:
            _log(f"清理歷史失敗：{type(exc).__name__}")


def _loop() -> None:
    while not _stop.wait(config.maintenance_tick_seconds):
        run_once()


def start() -> None:
    global _thread
    if not config.maintenance_enabled or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="token-tracker-maintenance", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
