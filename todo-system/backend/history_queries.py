"""歷史紀錄的查詢：時間軸（篩選＋翻頁）、統計、篩選選項、CSV 匯出。全部唯讀。

日期一律用台灣時間（config.history_timezone）切一天的邊界，畫面上的日期與時間也由資料庫用同一個時區算好再回傳，
所以畫面、統計與匯出的 CSV 對「這是哪一天的事」永遠一致，不受瀏覽器所在時區影響。
"""

import csv
import io
from dataclasses import dataclass
from datetime import date

from . import history
from .config import config
from .database import cursor, transaction
from .errors import ApiError

MAX_PAGE = 200
EXPORT_LIMIT = 50000
EXPORT_BATCH = 1000
MAX_KEYWORD = 100


@dataclass
class Filters:
    date_from: str | None = None
    date_to: str | None = None
    actor: str | None = None
    board_id: int | None = None
    group: str | None = None
    action: str | None = None
    source: str | None = None
    q: str | None = None
    card_id: int | None = None

    def validate(self) -> "Filters":
        for name in ("date_from", "date_to"):
            value = getattr(self, name)
            if value:
                try:
                    date.fromisoformat(value)
                except ValueError:
                    raise ApiError("日期格式不正確（要 YYYY-MM-DD）", 422) from None
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ApiError("開始日期不能晚於結束日期", 422)
        if self.group and self.group not in history.GROUP_LABELS:
            raise ApiError("不認得這個操作分類", 422)
        if self.action and self.action not in history.ACTIONS:
            raise ApiError("不認得這個操作類型", 422)
        if self.source and self.source not in ("manual", "system"):
            raise ApiError("來源只能是 manual 或 system", 422)
        if self.q and len(self.q) > MAX_KEYWORD:
            raise ApiError(f"關鍵字最多 {MAX_KEYWORD} 個字", 422)
        return self


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_where(filters: Filters, skip: tuple[str, ...] = (), alias: str = "h") -> tuple[str, list]:
    """WHERE 條件與參數。skip 是統計「依成員／依看板」時要略過自己那一項的篩選（才看得到其他選項各有多少）。"""
    parts: list[str] = []
    params: list = []
    tz = config.history_timezone
    if filters.date_from and "date" not in skip:
        parts.append(f"{alias}.occurred_at >= (%s::date)::timestamp AT TIME ZONE %s")
        params += [filters.date_from, tz]
    if filters.date_to and "date" not in skip:
        parts.append(f"{alias}.occurred_at < (%s::date + 1)::timestamp AT TIME ZONE %s")
        params += [filters.date_to, tz]
    if filters.actor and "actor" not in skip:
        parts.append(f"{alias}.actor_username = %s")
        params.append(filters.actor)
    if filters.board_id is not None and "board" not in skip:
        parts.append(f"{alias}.board_id = %s")
        params.append(filters.board_id)
    if filters.group and "group" not in skip:
        parts.append(f"{alias}.action = ANY(%s)")
        params.append(history.group_actions(filters.group))
    if filters.action and "group" not in skip:
        parts.append(f"{alias}.action = %s")
        params.append(filters.action)
    if filters.source and "source" not in skip:
        parts.append(f"{alias}.source = %s")
        params.append(filters.source)
    if filters.card_id is not None:
        parts.append(f"{alias}.card_id = %s")
        params.append(filters.card_id)
    if filters.q and "q" not in skip:
        like = f"%{_escape_like(filters.q.strip())}%"
        columns = ("summary", "card_title", "list_title", "board_title", "entity_label", "actor_name")
        clause = " OR ".join(f"{alias}.{column} ILIKE %s" for column in columns)
        clause += f" OR {alias}.changes::text ILIKE %s"
        parts.append(f"({clause})")
        params += [like] * (len(columns) + 1)
    return (" AND ".join(parts) if parts else "TRUE"), params


def _begin(cur) -> None:
    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")


_EVENT_COLUMNS = (
    "h.id, h.occurred_at, h.actor_username, h.actor_name, h.source, h.imported, h.action, h.entity, h.entity_id, h.entity_label, "
    "h.board_id, h.board_title, h.list_id, h.list_title, h.card_id, h.card_title, h.summary, h.changes, "
    "to_char(h.occurred_at AT TIME ZONE %s, 'YYYY-MM-DD') AS day, to_char(h.occurred_at AT TIME ZONE %s, 'HH24:MI:SS') AS clock, "
    "(c.id IS NOT NULL) AS card_exists, l.board_id AS card_board_id"
)
_EVENT_FROM = "history_events h LEFT JOIN cards c ON c.id = h.card_id LEFT JOIN lists l ON l.id = c.list_id"


def _event(row) -> dict:
    meta = history.ACTIONS.get(row["action"])
    return {
        "id": row["id"],
        "at": row["occurred_at"].isoformat(),
        "day": row["day"],
        "time": row["clock"],
        "actorUsername": row["actor_username"],
        "actorName": row["actor_name"] or row["actor_username"],
        "source": row["source"],
        "imported": row["imported"],
        "action": row["action"],
        "actionLabel": meta[2] if meta else row["action"],
        "group": meta[1] if meta else "",
        "entity": row["entity"],
        "entityId": row["entity_id"],
        "entityLabel": row["entity_label"],
        "boardId": row["board_id"],
        "boardTitle": row["board_title"],
        "listId": row["list_id"],
        "listTitle": row["list_title"],
        "cardId": row["card_id"],
        "cardTitle": row["card_title"],
        "summary": row["summary"],
        "changes": row["changes"] or [],
        # 卡片還在：給畫面連回那張卡片（卡片所在看板用「現在」的，不是事情發生當時的）；已刪除就標示「卡片已刪除」。
        "cardExists": bool(row["card_exists"]),
        "cardBoardId": row["card_board_id"],
    }


def search(filters: Filters, limit: int = 50, before: int | None = None) -> dict:
    """時間軸：由新到舊，用 id 往後翻（id 的順序就是寫入的時間順序）。第一頁另外回總筆數。"""
    limit = max(1, min(limit, MAX_PAGE))
    where, params = build_where(filters)
    tz = config.history_timezone
    with transaction() as conn:
        cur = cursor(conn)
        _begin(cur)
        page_sql = f"SELECT {_EVENT_COLUMNS} FROM {_EVENT_FROM} WHERE {where}"
        page_params = [tz, tz, *params]
        if before is not None:
            page_sql += " AND h.id < %s"
            page_params.append(before)
        cur.execute(page_sql + " ORDER BY h.id DESC LIMIT %s", [*page_params, limit + 1])
        rows = cur.fetchall()
        total = None
        if before is None:
            cur.execute(f"SELECT count(*) AS n FROM history_events h WHERE {where}", params)
            total = int(cur.fetchone()["n"])
    has_more = len(rows) > limit
    events = [_event(row) for row in rows[:limit]]
    return {"events": events, "hasMore": has_more, "nextBefore": events[-1]["id"] if has_more and events else None, "total": total}


def stats(filters: Filters) -> dict:
    """目前篩選結果的統計。依成員／看板／操作分類各自略過「自己那一項」的篩選，
    這樣選了某位成員之後，仍看得到其他成員各有多少（點一下就能切換）。"""
    with transaction() as conn:
        cur = cursor(conn)
        _begin(cur)
        where, params = build_where(filters)
        cur.execute(f"SELECT count(*) AS n FROM history_events h WHERE {where}", params)
        total = int(cur.fetchone()["n"])

        where, params = build_where(filters, skip=("actor",))
        cur.execute(
            f"SELECT h.actor_username, (array_agg(h.actor_name ORDER BY h.id DESC))[1] AS name, count(*) AS n "
            f"FROM history_events h WHERE {where} GROUP BY h.actor_username ORDER BY n DESC, h.actor_username",
            params,
        )
        actors = [{"username": row["actor_username"], "name": row["name"] or row["actor_username"], "count": row["n"]} for row in cur.fetchall()]

        where, params = build_where(filters, skip=("board",))
        cur.execute(
            f"SELECT h.board_id, (array_agg(h.board_title ORDER BY h.id DESC))[1] AS title, count(*) AS n, bool_or(b.id IS NOT NULL) AS alive "
            f"FROM history_events h LEFT JOIN boards b ON b.id = h.board_id WHERE {where} AND h.board_id IS NOT NULL "
            f"GROUP BY h.board_id ORDER BY n DESC, h.board_id",
            params,
        )
        boards = [{"id": row["board_id"], "title": row["title"], "count": row["n"], "exists": bool(row["alive"])} for row in cur.fetchall()]

        where, params = build_where(filters, skip=("group",))
        cur.execute(f"SELECT h.action, count(*) AS n FROM history_events h WHERE {where} GROUP BY h.action", params)
        by_action = {row["action"]: row["n"] for row in cur.fetchall()}

        where, params = build_where(filters, skip=("source",))
        cur.execute(f"SELECT h.source, count(*) AS n FROM history_events h WHERE {where} GROUP BY h.source", params)
        sources = {"manual": 0, "system": 0}
        sources.update({row["source"]: row["n"] for row in cur.fetchall()})

    groups = []
    for group, label in history.GROUP_LABELS.items():
        count = sum(n for action, n in by_action.items() if action in history.ACTIONS and history.ACTIONS[action][1] == group)
        groups.append({"group": group, "label": label, "count": count})
    actions = [
        {"action": action, "label": history.ACTIONS[action][2], "group": history.ACTIONS[action][1], "count": n}
        for action, n in sorted(by_action.items(), key=lambda item: -item[1]) if action in history.ACTIONS
    ]
    return {"total": total, "actors": actors, "boards": boards, "groups": groups, "actions": actions, "sources": sources}


def meta() -> dict:
    """篩選用的選項：有出現過的成員與看板、所有操作類型（依分類）、紀錄涵蓋的期間。"""
    with transaction() as conn:
        cur = cursor(conn)
        _begin(cur)
        cur.execute(
            "SELECT actor_username, (array_agg(actor_name ORDER BY id DESC))[1] AS name, count(*) AS n FROM history_events "
            "GROUP BY actor_username ORDER BY n DESC, actor_username"
        )
        actors = [{"username": row["actor_username"], "name": row["name"] or row["actor_username"]} for row in cur.fetchall()]
        cur.execute(
            "SELECT h.board_id, (array_agg(h.board_title ORDER BY h.id DESC))[1] AS title, bool_or(b.id IS NOT NULL) AS alive "
            "FROM history_events h LEFT JOIN boards b ON b.id = h.board_id WHERE h.board_id IS NOT NULL "
            "GROUP BY h.board_id ORDER BY max(h.id) DESC"
        )
        boards = [{"id": row["board_id"], "title": row["title"], "exists": bool(row["alive"])} for row in cur.fetchall()]
        cur.execute(
            "SELECT count(*) AS n, to_char(min(occurred_at) AT TIME ZONE %s, 'YYYY-MM-DD') AS first_day, "
            "to_char(max(occurred_at) AT TIME ZONE %s, 'YYYY-MM-DD') AS last_day, "
            "to_char(now() AT TIME ZONE %s, 'YYYY-MM-DD') AS today FROM history_events",
            (config.history_timezone,) * 3,
        )
        span = cur.fetchone()
    return {
        "timezone": config.history_timezone,
        "total": int(span["n"]),
        "firstDay": span["first_day"],
        "lastDay": span["last_day"],
        "today": span["today"],
        "actors": actors,
        "boards": boards,
        "groups": [
            {
                "group": group,
                "label": label,
                "actions": [{"action": action, "label": history.ACTIONS[action][2]} for action in history.group_actions(group)],
            }
            for group, label in history.GROUP_LABELS.items()
        ],
    }


# ── CSV 匯出 ────────────────────────────────────────────────────────────

CSV_HEADER = ["時間（台灣時間）", "操作者", "來源", "操作類型", "看板", "列表", "卡片", "說明", "改了什麼", "卡片編號", "匯入的舊活動"]


def _safe_cell(value) -> str:
    """試算表會把「=、+、-、@」開頭的儲存格當公式執行；卡片標題與留言是別人打的字，一律前面補單引號擋掉。"""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _describe_changes(changes: list) -> str:
    lines = []
    for item in changes or []:
        field = item.get("field", "")
        if "before" in item and "after" in item:
            lines.append(f"{field}：{item['before']} → {item['after']}")
        elif "after" in item:
            lines.append(f"{field}：{item['after']}")
        elif "before" in item:
            lines.append(f"{field}（原本）：{item['before']}")
    return "\n".join(lines)


def export_csv(filters: Filters):
    """依目前的篩選由新到舊逐批讀出、產生 CSV（UTF-8 含 BOM，Excel 直接開得起來）。最多 EXPORT_LIMIT 筆；
    超過的話最後多一列說明（不會默默少），請縮小期間再匯出。"""
    where, params = build_where(filters)
    tz = config.history_timezone

    def rows():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(CSV_HEADER)
        yield "﻿" + buffer.getvalue()
        sent, last_id = 0, None
        while sent < EXPORT_LIMIT:
            batch_limit = min(EXPORT_BATCH, EXPORT_LIMIT - sent)
            sql = f"SELECT {_EVENT_COLUMNS} FROM {_EVENT_FROM} WHERE {where}"
            args = [tz, tz, *params]
            if last_id is not None:
                sql += " AND h.id < %s"
                args.append(last_id)
            with transaction() as conn:
                cur = cursor(conn)
                _begin(cur)
                cur.execute(sql + " ORDER BY h.id DESC LIMIT %s", [*args, batch_limit])
                batch = cur.fetchall()
            if not batch:
                return
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            for row in batch:
                event = _event(row)
                writer.writerow([
                    _safe_cell(f"{event['day']} {event['time']}"),
                    _safe_cell(event["actorName"]),
                    "系統自動" if event["source"] == "system" else "人工操作",
                    _safe_cell(event["actionLabel"]),
                    _safe_cell(event["boardTitle"]),
                    _safe_cell(event["listTitle"]),
                    _safe_cell(event["cardTitle"]),
                    _safe_cell(event["summary"]),
                    _safe_cell(_describe_changes(event["changes"])),
                    event["cardId"] if event["cardId"] is not None else "",
                    "是" if event["imported"] else "",
                ])
            yield buffer.getvalue()
            sent += len(batch)
            last_id = batch[-1]["id"]
            if len(batch) < batch_limit:
                return
        # 到上限了：還有沒有更早的紀錄？有的話要講，不要讓人以為這就是全部。
        with transaction() as conn:
            cur = cursor(conn)
            _begin(cur)
            cur.execute(f"SELECT EXISTS (SELECT 1 FROM history_events h WHERE {where} AND h.id < %s) AS more", [*params, last_id])
            if cur.fetchone()["more"]:
                buffer = io.StringIO()
                csv.writer(buffer).writerow([f"（匯出上限 {EXPORT_LIMIT} 筆，還有更早的紀錄沒有列出，請縮小期間後再匯出）"])
                yield buffer.getvalue()

    return rows()
