"""歷史與每日用量（企劃書 v2 3.3～3.5）。

額度一重設，上一個週期的數字就消失了，所以要在重設之前存下來：
  * 收到回報時，拿它跟「上一份快照」比：重設時間往後移了＝上一個週期結束了，把上一份快照裡最後的用量存成一筆；
    同時把「這次比上次增加了多少」累計進當天的每日用量。
  * 重設時間到了、卻沒有新回報（電腦關機）：由維護程序補存上一個週期，標示為推估。
只有百分比與時間：沒有對話、沒有 token 數、沒有憑證。
"""

import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import database
from .config import config
from .database import cursor

WINDOWS = ("five_hour", "weekly")
# 欄位名稱只能從這張白名單來（SQL 裡要拼欄位名稱，不能是使用者輸入）。
COLUMNS = {"five_hour": ("five_hour_used_percent", "five_hour_resets_at"), "weekly": ("weekly_used_percent", "weekly_resets_at")}
SAME_PERIOD_TOLERANCE = 600  # 重設時間差不到 10 分鐘視為同一個週期（供應商回報的秒數會有抖動）


def _tz() -> ZoneInfo:
    return ZoneInfo(config.history_timezone)


def local_date(now_ts: float) -> date:
    return datetime.fromtimestamp(now_ts, _tz()).date()


def estimate_gap_seconds() -> int:
    """最後一次回報離週期結束超過這麼久，就當成「推估」（至少 15 分鐘，至少是回報間隔的 3 倍）。"""
    return max(900, 3 * config.report_interval_seconds)


def _ts(value) -> float | None:
    return value.timestamp() if value is not None else None


def _archive(cur, account_id, window_id: str, period_end_ts: float, used, last_seen_ts: float | None) -> None:
    """存下一個結束的週期；同一個週期重複存會被唯一限制擋掉（沒有副作用）。"""
    if used is None or period_end_ts is None:
        return
    seen = last_seen_ts if last_seen_ts is not None else period_end_ts
    estimated = period_end_ts - seen > estimate_gap_seconds()
    cur.execute(
        """INSERT INTO period_history (account_id, window_id, period_end, final_used_percent, last_seen_at, estimated)
           VALUES (%s, %s, to_timestamp(%s::double precision), %s, to_timestamp(%s::double precision), %s)
           ON CONFLICT (account_id, window_id, period_end) DO NOTHING""",
        (str(account_id), window_id, period_end_ts, float(used), seen, estimated),
    )


def on_report(cur, account_id, prior: dict | None, windows: dict, now_ts: float) -> None:
    """處理一次「成功」的回報（在回報的資料庫交易裡呼叫）。

    prior：覆蓋之前的上一份快照（沒有就是 None）。windows：{"five_hour": (已用, 重設時間 epoch|None) 或 (None, None), "weekly": …}。
    """
    prior = prior or {}
    prior_seen = _ts(prior.get("last_ok_at"))
    weekly_added = 0.0
    five_peak = 0.0
    five_periods = 0

    for window_id in WINDOWS:
        used, resets = windows.get(window_id, (None, None))
        used_column, reset_column = COLUMNS[window_id]
        old_used = prior.get(used_column)
        old_used = float(old_used) if old_used is not None else None
        old_resets = _ts(prior.get(reset_column))

        # 1. 上一個週期結束了嗎？
        if old_used is not None and old_resets is not None:
            moved_on = resets is not None and resets > old_resets + SAME_PERIOD_TOLERANCE
            ended_without_new = resets is None and old_resets <= now_ts
            if moved_on or ended_without_new:
                _archive(cur, account_id, window_id, old_resets, old_used, prior_seen)

        if used is None:
            continue
        used = float(used)
        new_period = old_resets is None or resets is None or abs((resets or 0) - old_resets) > SAME_PERIOD_TOLERANCE

        # 2. 這次增加了多少？（第一次回報只是起點，不算用量。）
        if window_id == "weekly":
            if old_used is not None:
                weekly_added = used if (new_period and old_resets is not None) else max(0.0, used - old_used)
        else:
            five_peak = used
            started_using = used > 0 and (old_used is None or old_used == 0 or (new_period and old_resets is not None))
            if started_using:
                five_periods = 1

    # 3. 當天有回報多久：兩次回報的間隔，但電腦關機造成的長空檔最多只算兩個回報間隔。
    reported = 0
    if prior_seen is not None:
        reported = int(max(0, min(now_ts - prior_seen, 2 * config.report_interval_seconds)))

    cur.execute(
        """INSERT INTO daily_usage (account_id, usage_date, weekly_added_percent, five_hour_peak_percent, five_hour_periods, reported_seconds, last_report_at)
           VALUES (%s, %s, %s, %s, %s, %s, to_timestamp(%s::double precision))
           ON CONFLICT (account_id, usage_date) DO UPDATE SET
               weekly_added_percent = daily_usage.weekly_added_percent + EXCLUDED.weekly_added_percent,
               five_hour_peak_percent = greatest(daily_usage.five_hour_peak_percent, EXCLUDED.five_hour_peak_percent),
               five_hour_periods = daily_usage.five_hour_periods + EXCLUDED.five_hour_periods,
               reported_seconds = daily_usage.reported_seconds + EXCLUDED.reported_seconds,
               last_report_at = EXCLUDED.last_report_at""",
        (str(account_id), local_date(now_ts), round(weekly_added, 2), five_peak, five_periods, reported, now_ts),
    )


def close_ended_periods(now_ts: float | None = None) -> int:
    """重設時間到了、卻沒有新回報（例如電腦關機）：用最後一次回報補存上一個週期。回傳這次補存幾筆。"""
    now_ts = time.time() if now_ts is None else now_ts
    stored = 0
    with database.transaction() as conn, cursor(conn) as cur:
        for window_id in WINDOWS:
            used_column, reset_column = COLUMNS[window_id]  # 固定的欄位名稱，不含任何使用者輸入
            cur.execute(
                f"""SELECT s.account_id, s.{used_column} AS used, s.{reset_column} AS period_end, s.last_ok_at
                    FROM snapshots s
                    WHERE s.{reset_column} <= to_timestamp(%s::double precision) AND s.{used_column} IS NOT NULL
                      AND NOT EXISTS (SELECT 1 FROM period_history h WHERE h.account_id = s.account_id
                                      AND h.window_id = %s AND h.period_end = s.{reset_column})""",  # nosec B608
                (now_ts, window_id),
            )
            for row in cur.fetchall():
                _archive(cur, row["account_id"], window_id, row["period_end"].timestamp(), row["used"], _ts(row["last_ok_at"]))
                stored += cur.rowcount
    return stored


def purge_old(now_ts: float | None = None) -> int:
    """刪掉超過保留期限的歷史（預設一年）。"""
    now_ts = time.time() if now_ts is None else now_ts
    cutoff_date = local_date(now_ts) - timedelta(days=config.history_retention_days)
    cutoff_ts = now_ts - config.history_retention_days * 86400
    with database.transaction() as conn, cursor(conn) as cur:
        cur.execute("DELETE FROM period_history WHERE period_end < to_timestamp(%s::double precision)", (cutoff_ts,))
        removed = cur.rowcount
        cur.execute("DELETE FROM daily_usage WHERE usage_date < %s", (cutoff_date,))
        return removed + cur.rowcount


def build_history(account_id, days: int = 30, now_ts: float | None = None) -> dict:
    """給畫面用的歷史：最近 days 天的每日用量（沒有資料的日子也補上，標示沒有回報）與最近各週期重設前的用量。"""
    now_ts = time.time() if now_ts is None else now_ts
    days = max(1, min(int(days), config.history_retention_days))
    today = local_date(now_ts)
    first_day = today - timedelta(days=days - 1)
    rows = database.fetch_all(
        """SELECT usage_date, weekly_added_percent, five_hour_peak_percent, five_hour_periods, reported_seconds
           FROM daily_usage WHERE account_id = %s AND usage_date >= %s ORDER BY usage_date""",
        (str(account_id), first_day),
    )
    by_date = {row["usage_date"]: row for row in rows}
    daily = []
    for offset in range(days):
        day = first_day + timedelta(days=offset)
        row = by_date.get(day)
        daily.append({
            "date": day.isoformat(),
            "has_data": row is not None,
            "weekly_added_percent": float(row["weekly_added_percent"]) if row else 0.0,
            "five_hour_peak_percent": float(row["five_hour_peak_percent"]) if row else 0.0,
            "five_hour_periods": int(row["five_hour_periods"]) if row else 0,
            "reported_hours": round(row["reported_seconds"] / 3600, 1) if row else 0.0,
        })
    periods = {}
    for window_id in WINDOWS:
        found = database.fetch_all(
            """SELECT period_end, final_used_percent, estimated FROM period_history
               WHERE account_id = %s AND window_id = %s ORDER BY period_end DESC LIMIT 30""",
            (str(account_id), window_id),
        )
        periods[window_id] = [
            {"ended_at": int(row["period_end"].timestamp()), "final_used_percent": float(row["final_used_percent"]), "estimated": bool(row["estimated"])}
            for row in found
        ]
    first = database.fetch_one(
        "SELECT least((SELECT min(usage_date) FROM daily_usage WHERE account_id = %s), (SELECT min(period_end)::date FROM period_history WHERE account_id = %s)) AS first_day",
        (str(account_id), str(account_id)),
    )
    return {
        "days": days,
        "timezone": config.history_timezone,
        "tracking_since": first["first_day"].isoformat() if first and first["first_day"] else None,
        "retention_days": config.history_retention_days,
        "daily": daily,
        "periods": periods,
    }
