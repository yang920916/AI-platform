"""建議問題的計數（V1-S6-08）。只有編號與次數：沒有人、沒有問題文字。

- suggestion_clicks：每顆建議問題每天被點幾次。
- answer_feedback.suggestion_id：從建議問題開始的回答，員工按了「有幫助／沒幫助」。
兩者合起來決定哪些建議問題優先出現（見 suggestions.weight）。"""

from . import database
from .config import config

# 排序只看最近這段時間的點擊，舊的熱門問題不會永遠霸佔；回饋也一樣看這段。
RANK_DAYS = 30
RETENTION_DAYS = 90


def record_click(suggestion_id: str) -> None:
    """今天這顆建議問題的點擊次數加一。不檢查編號是否真的存在（建議問題在 RAG，隨時會被換掉），只是計數。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "INSERT INTO suggestion_clicks (day, suggestion_id, clicks) VALUES ((now() AT TIME ZONE %s)::date, %s, 1) "
            "ON CONFLICT (day, suggestion_id) DO UPDATE SET clicks = suggestion_clicks.clicks + 1",
            (config.timezone, suggestion_id),
        )


def stats_for(ids: list[str]) -> dict[str, dict]:
    """給一批建議問題編號，回 {編號: {"clicks": 近 30 天點擊, "good": 有幫助, "bad": 沒幫助}}；沒有紀錄的不在結果裡。"""
    if not ids:
        return {}
    result: dict[str, dict] = {}
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "SELECT suggestion_id::text AS id, sum(clicks) AS clicks FROM suggestion_clicks "
            "WHERE suggestion_id = ANY(%s::uuid[]) AND day >= (now() AT TIME ZONE %s)::date - %s GROUP BY 1",
            (ids, config.timezone, RANK_DAYS),
        )
        for row in cur.fetchall():
            result[row["id"]] = {"clicks": int(row["clicks"]), "good": 0, "bad": 0}
        cur.execute(
            "SELECT suggestion_id::text AS id, count(*) FILTER (WHERE rating='helpful') AS good, "
            "count(*) FILTER (WHERE rating='not_helpful') AS bad FROM answer_feedback "
            "WHERE suggestion_id = ANY(%s::uuid[]) AND updated_at >= now() - make_interval(days => %s) GROUP BY 1",
            (ids, RANK_DAYS),
        )
        for row in cur.fetchall():
            entry = result.setdefault(row["id"], {"clicks": 0, "good": 0, "bad": 0})
            entry["good"], entry["bad"] = int(row["good"]), int(row["bad"])
    return result


def summary(days: int) -> dict:
    """管理頁的數字：最近 days 天建議問題被點了幾次、被點過的有幾顆不同的，以及從建議問題開始的回答得到的評價。"""
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "SELECT coalesce(sum(clicks), 0) AS clicks, count(DISTINCT suggestion_id) AS distinct_suggestions "
            "FROM suggestion_clicks WHERE day >= (now() AT TIME ZONE %s)::date - %s",
            (config.timezone, days - 1),
        )
        clicks = cur.fetchone()
        cur.execute(
            "SELECT count(*) FILTER (WHERE rating='helpful') AS good, count(*) FILTER (WHERE rating='not_helpful') AS bad "
            "FROM answer_feedback WHERE suggestion_id IS NOT NULL AND updated_at >= now() - make_interval(days => %s)",
            (days,),
        )
        feedback = cur.fetchone()
    return {
        "clicks": int(clicks["clicks"]), "distinct": int(clicks["distinct_suggestions"]),
        "helpful": int(feedback["good"]), "not_helpful": int(feedback["bad"]),
    }


def purge_expired(days: int = RETENTION_DAYS) -> int:
    with database.transaction() as conn, database.cursor(conn) as cur:
        cur.execute(
            "DELETE FROM suggestion_clicks WHERE day < (now() AT TIME ZONE %s)::date - %s", (config.timezone, days),
        )
        return cur.rowcount
