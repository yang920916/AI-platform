"""管理頁用的資料：統計（只有數字）與管理者調整過的設定。

統計只從稽核表（query_audit：誰、何時、查了幾個知識庫、結果、是否深入、各種耗時、是否失敗）與回饋表
（answer_feedback：評價）算，**絕不碰 conversations／messages**，所以這裡寫不出任何員工的問題、回答、出處或標題。"""

import json

from . import database, suggestion_store
from .config import config

MAX_DAYS = 90


def read_settings() -> dict:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute("SELECT key, value FROM settings")
        return {row["key"]: row["value"] for row in cur.fetchall()}


def write_settings(values: dict, user_id: str) -> None:
    """一次寫入（同一個 transaction）；任何一項失敗就全部不存。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        for key, value in values.items():
            cur.execute(
                "INSERT INTO settings(key,value,updated_by) VALUES (%s,%s::jsonb,%s) "
                "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()",
                (key, json.dumps(value), user_id),
            )


def _number(value, digits: int | None = None):
    if value is None:
        return None
    return round(float(value), digits) if digits is not None else int(round(float(value)))


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def stats(days: int) -> dict:
    """最近 days 天（含今天，以 config.timezone 的日期算）的使用統計。全部是計數、比例與時間，不含任何文字。"""
    days = max(1, min(int(days), MAX_DAYS))
    since = "(date_trunc('day', now() AT TIME ZONE %s) - make_interval(days => %s)) AT TIME ZONE %s"
    params = (config.timezone, days - 1, config.timezone)
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            f"""
            SELECT count(*) AS total,
                   count(DISTINCT user_id) AS users,
                   count(*) FILTER (WHERE deep) AS deep,
                   count(*) FILTER (WHERE failed) AS failed,
                   count(*) FILTER (WHERE NOT failed AND state IN ('grounded','partial')) AS grounded,
                   count(*) FILTER (WHERE NOT failed AND state IN ('general','not_found')) AS not_found,
                   count(*) FILTER (WHERE NOT failed AND state = 'unavailable') AS kb_unavailable,
                   count(*) FILTER (WHERE queue_ms > 0) AS queued,
                   avg(queue_ms) FILTER (WHERE queue_ms > 0) AS queue_avg_ms,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY first_token_ms) FILTER (WHERE first_token_ms IS NOT NULL) AS first_p50,
                   percentile_cont(0.9) WITHIN GROUP (ORDER BY first_token_ms) FILTER (WHERE first_token_ms IS NOT NULL) AS first_p90,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) FILTER (WHERE NOT failed) AS total_p50,
                   percentile_cont(0.9) WITHIN GROUP (ORDER BY duration_ms) FILTER (WHERE NOT failed) AS total_p90
            FROM query_audit WHERE occurred_at >= {since}
            """,
            params,
        )
        row = cur.fetchone()
        cur.execute(
            f"SELECT count(*) FILTER (WHERE rating='helpful') AS helpful, "
            f"count(*) FILTER (WHERE rating='not_helpful') AS not_helpful FROM answer_feedback WHERE updated_at >= {since}",
            params,
        )
        feedback = cur.fetchone()
        cur.execute(
            f"SELECT (occurred_at AT TIME ZONE %s)::date AS day, count(*) AS total, "
            f"count(*) FILTER (WHERE failed) AS failed, count(*) FILTER (WHERE deep) AS deep "
            f"FROM query_audit WHERE occurred_at >= {since} GROUP BY 1 ORDER BY 1",
            (config.timezone, *params),
        )
        daily = [
            {"day": item["day"].isoformat(), "total": item["total"], "failed": item["failed"], "deep": item["deep"]}
            for item in cur.fetchall()
        ]
    total = int(row["total"])
    # 建議問題的點擊與從建議開始的回答的評價（只有數字；建議問題的文字在知識庫，這裡沒有）。
    try:
        suggestions = suggestion_store.summary(days)
    except Exception:
        suggestions = {"clicks": 0, "distinct": 0, "helpful": 0, "not_helpful": 0}
    rated = int(feedback["helpful"]) + int(feedback["not_helpful"])
    answered = total - int(row["failed"])
    return {
        "days": days,
        "timezone": config.timezone,
        "total": total,
        "users": int(row["users"]),
        "deep": int(row["deep"]),
        "failed": int(row["failed"]),
        "failure_rate": _ratio(int(row["failed"]), total),
        "answers": {
            "grounded": int(row["grounded"]), "not_found": int(row["not_found"]), "kb_unavailable": int(row["kb_unavailable"]),
            "grounded_rate": _ratio(int(row["grounded"]), answered), "not_found_rate": _ratio(int(row["not_found"]), answered),
        },
        "feedback": {
            "helpful": int(feedback["helpful"]), "not_helpful": int(feedback["not_helpful"]), "rated": rated,
            "helpful_rate": _ratio(int(feedback["helpful"]), rated), "rated_rate": _ratio(rated, answered),
        },
        "timings_ms": {
            "first_token_p50": _number(row["first_p50"]), "first_token_p90": _number(row["first_p90"]),
            "total_p50": _number(row["total_p50"]), "total_p90": _number(row["total_p90"]),
            "queued": int(row["queued"]), "queue_avg": _number(row["queue_avg_ms"]),
        },
        "daily": daily,
        "suggestions": suggestions,
    }
