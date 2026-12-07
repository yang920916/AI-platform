"""主管在後台看每日提醒的狀態、預覽今天會寄什麼、寄一則測試通知給自己。"""

import time

from ..config import config
from ..database import cursor, transaction
from ..errors import ApiError
from . import digest, iam_notify
from .runner import local_now


def _display_names(cur, usernames: list[str]) -> dict[str, str]:
    if not usernames:
        return {}
    cur.execute("SELECT username, display_name FROM people WHERE username = ANY(%s)", (usernames,))
    return {row["username"]: row["display_name"] for row in cur.fetchall()}


def status() -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT run_date, status, recipients, sent, failed, finished_at FROM reminder_runs ORDER BY run_date DESC LIMIT 1")
        last = cur.fetchone()
        failures = []
        if last:
            cur.execute(
                "SELECT username, last_error FROM reminder_deliveries WHERE run_date = %s AND status = 'failed' ORDER BY username LIMIT 20",
                (last["run_date"],),
            )
            failed_rows = cur.fetchall()
            names = _display_names(cur, [row["username"] for row in failed_rows])
            failures = [{"username": r["username"], "name": names.get(r["username"], r["username"]), "error": r["last_error"] or ""} for r in failed_rows]
    return {
        "enabled": config.reminders_enabled,
        "configured": iam_notify.configured(),
        "time": f"{config.reminder_time:%H:%M}",
        "catchupUntil": f"{config.reminder_catchup_until:%H:%M}",
        "days": sorted(config.reminder_days),
        "last": None if last is None else {
            "date": last["run_date"].isoformat(), "status": last["status"], "recipients": last["recipients"],
            "sent": last["sent"], "failed": last["failed"], "failures": failures,
        },
    }


def preview() -> dict:
    """如果現在就是提醒時間，會寄給誰、寄什麼（不寄出）。週末也會算，方便主管檢查。"""
    today = local_now().date()
    with transaction() as conn:
        cur = cursor(conn)
        digests = digest.collect(cur, today)
        names = _display_names(cur, list(digests))
    recipients = []
    for username in sorted(digests):
        items = digests[username]
        title, message, target = digest.build(items)
        recipients.append(
            {"username": username, "name": names.get(username, username), "count": len(items), "counts": digest.counts(items),
             "title": title, "message": message, "targetPath": target}
        )
    return {"date": today.isoformat(), "recipients": recipients}


def send_test(user: dict) -> dict:
    """寄一則測試通知給目前登入的主管自己，確認 MK_Dashboard 到中央 IAM 通知中心的路通不通。"""
    if not iam_notify.configured():
        raise ApiError("尚未設定 MK_DASHBOARD_IAM_CLIENT_SECRET，無法送出通知", 503)
    username = str(user.get("username", "")).lower()
    today = local_now().date()
    with transaction() as conn:
        mine = digest.collect(cursor(conn), today).get(username)
    if mine:
        title, message, target = digest.build(mine)
        title, message = f"（測試）{title}", "這是測試通知，內容是你今天實際會收到的提醒。\n" + message
    else:
        title, message, target = "（測試）MK_Dashboard 每日提醒", "這是測試通知：從 MK_Dashboard 送到工具間通知中心的路徑正常。你今天沒有需要提醒的任務。", "/"
    result = iam_notify.send(username, f"mk-reminder-test:{username}:{int(time.time())}", title[:digest.TITLE_LIMIT], message[:digest.MESSAGE_LIMIT], target)
    if not result.ok:
        raise ApiError(f"測試通知送不出去：{result.error}", 502)
    return {"ok": True, "sentTo": username, "hadItems": bool(mine)}
