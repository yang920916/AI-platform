"""每日提醒的執行：領取今天的執行 → 逐人送出（失敗會重試）→ 收尾。

設計重點：
  * 同一天只會有一次執行：reminder_runs 以日期為主鍵，多個實例同時啟動時只有第一個領得到。
  * 送出時每位收件人在自己的交易裡處理（SELECT … FOR UPDATE SKIP LOCKED），多個實例不會重複送；
    就算重送，IAM 的 external_ref 也會讓它只更新同一則通知。
  * 送不出去（中央 IAM 暫時連不上）會依 5、10、15…分鐘（最多 30）重試，直到補送期限；
    服務重啟後會接著送。超過補送期限就放棄，記成失敗。收件人不存在或憑證錯誤這類「重試也沒用」
    的錯誤立刻記成失敗。
  * 時間一律由呼叫端傳入（tick(now)），所以可以不等到早上八點就完整測試。
"""

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..config import config
from ..database import cursor, transaction
from . import digest, iam_notify

RETRY_STEP_MINUTES = 5
RETRY_MAX_MINUTES = 30
TICK_BUDGET_SECONDS = 40


def local_now() -> datetime:
    return datetime.now(ZoneInfo(config.timezone))


def is_due(now: datetime) -> bool:
    """現在是提醒時間嗎？（設定的星期、到達提醒時間、還沒超過補送期限）"""
    return now.isoweekday() in config.reminder_days and config.reminder_time <= now.time() < config.reminder_catchup_until


def _claim_and_prepare(cur, today, now: datetime) -> None:
    """領取今天的執行（同一天只有第一個領到的人會做），並為每位有事項的人準備一則通知。"""
    cur.execute("INSERT INTO reminder_runs(run_date) VALUES (%s) ON CONFLICT DO NOTHING RETURNING run_date", (today,))
    if not cur.fetchone():
        return
    digests = digest.collect(cur, today)
    for username, items in digests.items():
        title, message, target = digest.build(items)
        cur.execute(
            "INSERT INTO reminder_deliveries(run_date, username, task_count, title, message, target_path, next_attempt_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (today, username, len(items), title, message, target, now),
        )
    cur.execute("UPDATE reminder_runs SET recipients = %s WHERE run_date = %s", (len(digests), today))


def _deliver_pending(today, now: datetime) -> int:
    """送出今天還在等待的通知，直到沒有可送的或用完這一輪的時間。回傳這一輪送出的數量。"""
    sent, deadline = 0, time.monotonic() + TICK_BUDGET_SECONDS
    while time.monotonic() < deadline:
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute(
                """
                SELECT username, title, message, target_path, attempts FROM reminder_deliveries
                 WHERE run_date = %s AND status = 'pending' AND next_attempt_at <= %s
                 ORDER BY username LIMIT 1 FOR UPDATE SKIP LOCKED
                """,
                (today, now),
            )
            row = cur.fetchone()
            if row is None:
                break
            result = iam_notify.send(row["username"], f"mk-reminder:{today.isoformat()}:{row['username']}", row["title"], row["message"], row["target_path"])
            attempts = row["attempts"] + 1
            if result.ok:
                cur.execute(
                    "UPDATE reminder_deliveries SET status = 'sent', attempts = %s, sent_at = %s, last_error = NULL WHERE run_date = %s AND username = %s",
                    (attempts, now, today, row["username"]),
                )
                sent += 1
            elif result.retry:
                delay = timedelta(minutes=min(RETRY_STEP_MINUTES * attempts, RETRY_MAX_MINUTES))
                cur.execute(
                    "UPDATE reminder_deliveries SET attempts = %s, next_attempt_at = %s, last_error = %s WHERE run_date = %s AND username = %s",
                    (attempts, now + delay, result.error, today, row["username"]),
                )
            else:
                cur.execute(
                    "UPDATE reminder_deliveries SET status = 'failed', attempts = %s, last_error = %s WHERE run_date = %s AND username = %s",
                    (attempts, result.error, today, row["username"]),
                )
    return sent


def _finalize(now: datetime) -> None:
    """收尾：過了補送期限（或已經是隔天）還沒送出的記成失敗；全部處理完的執行寫上結果。"""
    today = now.date()
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT run_date FROM reminder_runs WHERE status = 'running' FOR UPDATE")
        for run in cur.fetchall():
            expired = run["run_date"] < today or now.time() >= config.reminder_catchup_until
            if expired:
                cur.execute(
                    "UPDATE reminder_deliveries SET status = 'failed', last_error = COALESCE(last_error || '；', '') || %s WHERE run_date = %s AND status = 'pending'",
                    (f"超過補送期限（{config.reminder_catchup_until:%H:%M}）仍未送出", run["run_date"]),
                )
            cur.execute(
                """
                SELECT count(*) FILTER (WHERE status = 'pending') AS pending, count(*) FILTER (WHERE status = 'sent') AS sent,
                       count(*) FILTER (WHERE status = 'failed') AS failed
                  FROM reminder_deliveries WHERE run_date = %s
                """,
                (run["run_date"],),
            )
            tally = cur.fetchone()
            if tally["pending"]:
                continue
            status = "ok" if tally["failed"] == 0 else ("failed" if tally["sent"] == 0 else "partial")
            cur.execute(
                "UPDATE reminder_runs SET status = %s, sent = %s, failed = %s, finished_at = %s WHERE run_date = %s",
                (status, tally["sent"], tally["failed"], now, run["run_date"]),
            )


def tick(now: datetime | None = None) -> str:
    """做一輪：該領取就領取、送出等待中的、收尾。回傳這一輪的狀態（給記錄與測試用）。"""
    if not config.reminders_enabled:
        return "disabled"
    if not iam_notify.configured():
        return "not-configured"
    now = now or local_now()
    today = now.date()
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT 1 FROM reminder_runs WHERE run_date = %s", (today,))
        has_run = cur.fetchone() is not None
        if not has_run and is_due(now):
            _claim_and_prepare(cur, today, now)
            has_run = True
    if not has_run:
        _finalize(now)  # 還沒到時間（或今天不發）：只處理前幾天遺留的收尾
        return "not-due"
    sent = _deliver_pending(today, now)
    _finalize(now)
    return f"sent:{sent}"
