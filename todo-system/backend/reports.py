"""月度摘要：把一個月的歷史紀錄整理成「月報底稿」的資料，並存成當月快照。

數字全部由這裡從 history_events 計算（不經過 LLM），一個月的「一天」以台灣時間切（config.history_timezone）。
摘要存成快照（monthly_snapshots）：整理當下的內容原封不動保存，之後卡片再怎麼改、刪都不影響；
管理部可以按「重新整理」覆蓋，每月 1 日的自動整理只會建立還沒有的月份，絕不覆蓋已存在的。

各項的定義（月報裡每個數字都要追得到出處，所以寫在這裡）：
  * 新增的卡片：本月 card_created（人工）與 source_created（需求提報同步自動建立）的筆數。
  * 完成的卡片：本月內「最後一次」完成／取消完成的紀錄是「完成」的卡片（完成後又取消的不算；完成又被刪掉的仍算）。
  * 移動的卡片：本月至少移到別的列表一次的卡片張數（只換順序、放回原位不算）。
  * 完成的待辦項目：同樣看本月內最後一次完成／取消完成，最後是「完成」的項目數。
  * 留言：新增與回覆的筆數（修改、刪除不算）。
  * 有進展、但還沒完成的卡片：本月有移動、完成待辦項目、留言、改描述、新增附件或需求資訊更新，
    而且到月底（或整理當下）還沒標示完成、也沒被刪除的卡片。
  * 逾期未完成：整理當下還在、沒標示完成、到期日早於「月底隔天與今天兩者較早的那天」的卡片（現況，不是歷史）。
  * 下月到期：整理當下還在、沒標示完成、到期日在下個月的卡片，給「下月預計工作」當素材。
  * 需求：本月 source_created 的卡片，狀態用整理當下卡片上的處理狀態（卡片已刪除就用建立當時的狀態）。
依成員的拆分只是數字素材，依姓名排列、不排名；系統自動的紀錄不算在任何成員頭上。
"""

import re
from datetime import date, timedelta

import psycopg2.extras

from .config import config
from .database import cursor, transaction
from .errors import ApiError

LIST_LIMIT = 200
MONTH_PATTERN = re.compile(r"^(\d{4})-(\d{2})$")
REQUEST_SUMMARY = re.compile(r"（(\S+) 狀態為「(.+?)」）")

PROGRESS_ACTIONS = {"card_moved", "item_done", "comment_added", "comment_replied", "description_changed", "attachment_added", "source_updated"}
WINDOW_ACTIONS = (
    "card_created", "source_created", "card_done", "card_undone", "card_moved", "item_done", "item_undone",
    "comment_added", "comment_replied", "description_changed", "attachment_added", "source_updated",
)


# ── 月份 ────────────────────────────────────────────────────────────────

def parse_month(text: str) -> date:
    match = MONTH_PATTERN.match(text or "")
    if not match:
        raise ApiError("月份格式不正確（要 YYYY-MM）", 422)
    year, month = int(match.group(1)), int(match.group(2))
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        raise ApiError("月份格式不正確（要 YYYY-MM）", 422)
    return date(year, month, 1)


def month_key(month: date) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def next_month(month: date) -> date:
    return date(month.year + (month.month == 12), month.month % 12 + 1, 1)


def previous_month(month: date) -> date:
    return date(month.year - (month.month == 1), (month.month - 2) % 12 + 1, 1)


def today() -> date:
    """台灣時間的今天（用資料庫算，跟歷史頁、CSV 的「一天」一致）。"""
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT (now() AT TIME ZONE %s)::date AS today", (config.history_timezone,))
        return cur.fetchone()["today"]


def current_month() -> date:
    return today().replace(day=1)


# ── 計算 ────────────────────────────────────────────────────────────────

def _blank_board(board_id, title):
    return {"id": board_id, "title": title, "created": 0, "completed": 0, "moved": 0, "itemsDone": 0, "comments": 0}


def _blank_member(username, name):
    return {"username": username, "name": name, "created": 0, "completed": 0, "moved": 0, "itemsDone": 0, "comments": 0}


def build_snapshot(month: date) -> dict:
    """整理某個月的摘要（唯讀，一個一致的資料庫快照）。回傳可以直接存成 JSON 的內容。"""
    tz = config.history_timezone
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute(
            "SELECT (%s::date)::timestamp AT TIME ZONE %s AS start_ts, ((%s::date + interval '1 month')::date)::timestamp AT TIME ZONE %s AS end_ts, "
            "(now() AT TIME ZONE %s)::date AS today, now() AS now_ts, "
            "(SELECT to_char(min(occurred_at) AT TIME ZONE %s, 'YYYY-MM-DD') FROM history_events) AS first_day",
            (month, tz, month, tz, tz, tz),
        )
        frame = cur.fetchone()
        start_ts, end_ts, today_date = frame["start_ts"], frame["end_ts"], frame["today"]
        after = next_month(month)
        reference = min(after, today_date)  # 逾期的判斷日：月底隔天與今天兩者較早的那天

        cur.execute(
            "SELECT id, action, entity_id, card_id, board_id, board_title, card_title, actor_username, actor_name, summary, "
            "to_char(occurred_at AT TIME ZONE %s, 'YYYY-MM-DD') AS day "
            "FROM history_events WHERE occurred_at >= %s AND occurred_at < %s AND action = ANY(%s) ORDER BY id",
            (tz, start_ts, end_ts, list(WINDOW_ACTIONS)),
        )
        events = [dict(row) for row in cur.fetchall()]

        boards: dict[int, dict] = {}
        members: dict[str, dict] = {}

        def board_of(event):
            return boards.setdefault(event["board_id"], _blank_board(event["board_id"], event["board_title"]))

        def member_of(event):
            if event["actor_username"] == "system":
                return None
            return members.setdefault(event["actor_username"], _blank_member(event["actor_username"], event["actor_name"] or event["actor_username"]))

        created, moved_cards, comments = [], {}, 0
        card_state: dict[int, dict] = {}
        item_state: dict = {}
        progress: dict[int, dict] = {}
        requests = []
        for event in events:
            action, card_id = event["action"], event["card_id"]
            board, member = board_of(event), member_of(event)
            board["title"] = event["board_title"] or board["title"]  # 同一個看板改過名，用最新的
            if action in ("card_created", "source_created"):
                board["created"] += 1
                if member:
                    member["created"] += 1
                created.append(event)
                if action == "source_created":
                    requests.append(event)
            elif action in ("card_done", "card_undone"):
                card_state[card_id] = event
            elif action == "card_moved":
                moved_cards.setdefault(card_id, set()).add(event["actor_username"])
                entry = progress.setdefault(card_id, _blank_progress(event))
                entry["moved"] += 1
            elif action in ("item_done", "item_undone"):
                item_state[event["entity_id"] if event["entity_id"] is not None else ("event", event["id"])] = event
            elif action in ("comment_added", "comment_replied"):
                comments += 1
                board["comments"] += 1
                if member:
                    member["comments"] += 1
                _blank_progress_for(progress, event)["comments"] += 1
            elif action == "description_changed":
                _blank_progress_for(progress, event)["descriptions"] += 1
            elif action == "attachment_added":
                _blank_progress_for(progress, event)["attachments"] += 1
            elif action == "source_updated":
                _blank_progress_for(progress, event)["requestUpdates"] += 1
            if action in PROGRESS_ACTIONS and card_id is not None:
                entry = _blank_progress_for(progress, event)
                entry["lastDay"] = event["day"]
                entry["title"] = event["card_title"] or entry["title"]

        completed = [event for event in card_state.values() if event["action"] == "card_done"]
        for event in completed:
            board_of(event)["completed"] += 1
            if member_of(event):
                member_of(event)["completed"] += 1
        done_items = [event for event in item_state.values() if event["action"] == "item_done"]
        for event in done_items:
            board_of(event)["itemsDone"] += 1
            if member_of(event):
                member_of(event)["itemsDone"] += 1
            if event["card_id"] is not None:
                _blank_progress_for(progress, event)["itemsDone"] += 1
        # 移動的卡片張數：每張卡片算一次，歸在它所在的看板（以及每位移動過它的成員名下）。
        moved_events = {event["card_id"]: event for event in events if event["action"] == "card_moved"}
        for card_id, event in moved_events.items():
            board_of(event)["moved"] += 1
            for username in moved_cards[card_id]:
                if username != "system" and username in members:
                    members[username]["moved"] += 1

        # 到月底已經完成或被刪掉的卡片，不算「有進展、還沒完成」。
        candidates = [card_id for card_id, entry in progress.items() if _has_progress(entry)]
        finished: set[int] = set()
        if candidates:
            cur.execute(
                "SELECT DISTINCT ON (card_id) card_id, action FROM history_events "
                "WHERE card_id = ANY(%s) AND action IN ('card_done', 'card_undone') AND occurred_at < %s ORDER BY card_id, id DESC",
                (candidates, end_ts),
            )
            finished = {row["card_id"] for row in cur.fetchall() if row["action"] == "card_done"}
            cur.execute("SELECT DISTINCT card_id FROM history_events WHERE card_id = ANY(%s) AND action = 'card_deleted' AND occurred_at < %s", (candidates, end_ts))
            finished |= {row["card_id"] for row in cur.fetchall()}

        # 整理當下卡片的現況（標題、看板、成員、需求狀態、是否還在）。
        wanted = {event["card_id"] for event in [*created, *completed] if event["card_id"] is not None} | set(candidates)
        live = _live_cards(cur, wanted)

        def card_entry(card_id, fallback_title, board_title, **extra):
            current = live.get(card_id)
            return {
                "cardId": card_id,
                "title": current["title"] if current else fallback_title,
                "boardId": current["board_id"] if current else None,
                "boardTitle": board_title,
                "exists": current is not None,
                "members": current["members"] if current else [],
                **extra,
            }

        completed_cards = [
            card_entry(event["card_id"], event["card_title"], event["board_title"], doneDate=event["day"], doneBy=event["actor_name"] or event["actor_username"])
            for event in sorted(completed, key=lambda e: e["id"], reverse=True)
        ]
        created_cards = [
            card_entry(event["card_id"], event["card_title"], event["board_title"], date=event["day"],
                       by="系統自動" if event["actor_username"] == "system" else (event["actor_name"] or event["actor_username"]), system=event["action"] == "source_created")
            for event in sorted(created, key=lambda e: e["id"], reverse=True)
        ]
        progress_cards = []
        for card_id in sorted((c for c in candidates if c not in finished), key=lambda c: (progress[c]["lastDay"], c), reverse=True):
            entry = progress[card_id]
            progress_cards.append(card_entry(
                card_id, entry["title"], entry["boardTitle"], lastDay=entry["lastDay"],
                moved=entry["moved"], itemsDone=entry["itemsDone"], comments=entry["comments"],
                descriptions=entry["descriptions"], attachments=entry["attachments"], requestUpdates=entry["requestUpdates"],
            ))

        overdue_cards = _due_cards(cur, "on_date < %s", (reference,), reference)
        upcoming_cards = _due_cards(cur, "on_date >= %s AND on_date < %s", (after, next_month(after)), None)

        request_items, by_status = [], {}
        for event in sorted(requests, key=lambda e: e["id"], reverse=True):
            parsed = REQUEST_SUMMARY.search(event["summary"] or "")
            current = live.get(event["card_id"])
            status = (current or {}).get("request_status") or (parsed.group(2) if parsed else "")
            ref = (current or {}).get("request_ref") or (parsed.group(1) if parsed else "")
            by_status[status or "未知"] = by_status.get(status or "未知", 0) + 1
            request_items.append({
                "ref": ref, "title": current["title"] if current else event["card_title"], "status": status or "未知",
                "cardId": event["card_id"], "boardId": current["board_id"] if current else None, "exists": current is not None, "date": event["day"],
            })

        cur.execute("SELECT id, position FROM boards")
        positions = {row["id"]: row["position"] for row in cur.fetchall()}

    board_rows = sorted(boards.values(), key=lambda b: (positions.get(b["id"], 10**6), b["id"]))
    member_rows = sorted(members.values(), key=lambda m: (m["name"], m["username"]))
    first_day = frame["first_day"]
    return {
        "month": month_key(month),
        "period": {"from": month.isoformat(), "to": (after - timedelta(days=1)).isoformat()},
        "timezone": tz,
        "asOf": frame["now_ts"].isoformat(),
        "today": today_date.isoformat(),
        # 歷史紀錄開始的那一天：整理的月份早於它（或跨過它）時，畫面要提醒「這之前沒有紀錄」。
        "historyFirstDay": first_day,
        "partialHistory": first_day is None or first_day > month.isoformat(),
        "totals": {
            "created": len(created), "completed": len(completed), "moved": len(moved_cards),
            "itemsDone": len(done_items), "comments": comments,
        },
        "boards": board_rows,
        "members": member_rows,
        "completedCards": completed_cards[:LIST_LIMIT],
        "createdCards": created_cards[:LIST_LIMIT],
        "progressCards": progress_cards[:LIST_LIMIT],
        "overdueCards": overdue_cards,
        "upcomingCards": upcoming_cards,
        "requests": {"created": len(request_items), "byStatus": by_status, "items": request_items[:LIST_LIMIT]},
        "truncated": {
            "completedCards": len(completed_cards) > LIST_LIMIT, "createdCards": len(created_cards) > LIST_LIMIT,
            "progressCards": len(progress_cards) > LIST_LIMIT, "requests": len(request_items) > LIST_LIMIT,
        },
    }


def _blank_progress(event):
    return {"title": event["card_title"], "boardTitle": event["board_title"], "lastDay": event["day"],
            "moved": 0, "itemsDone": 0, "comments": 0, "descriptions": 0, "attachments": 0, "requestUpdates": 0}


def _blank_progress_for(progress, event):
    return progress.setdefault(event["card_id"], _blank_progress(event))


def _has_progress(entry) -> bool:
    return any(entry[key] for key in ("moved", "itemsDone", "comments", "descriptions", "attachments", "requestUpdates"))


def _live_cards(cur, card_ids) -> dict[int, dict]:
    ids = sorted(card_ids)
    if not ids:
        return {}
    cur.execute(
        "SELECT c.id, c.title, c.source, c.source_ref, c.source_data->>'status' AS request_status, b.id AS board_id "
        "FROM cards c JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id WHERE c.id = ANY(%s)",
        (ids,),
    )
    cards = {row["id"]: {**row, "members": [], "request_ref": row["source_ref"] if row["source"] == "request" else None} for row in cur.fetchall()}
    cur.execute("SELECT card_id, display_name, username FROM card_members WHERE card_id = ANY(%s) ORDER BY added_at, username", (ids,))
    for row in cur.fetchall():
        if row["card_id"] in cards:
            cards[row["card_id"]]["members"].append(row["display_name"] or row["username"])
    return cards


DEADLINE_LABELS = {"due": "到期", "milestone": "階段截止"}


def _due_cards(cur, condition: str, params: tuple, reference: date | None) -> list[dict]:
    """還沒完成、有截止日的卡片。截止類＝到期日加上還沒達成的階段截止（card_deadlines）；開會、訪談不算。
    一張卡片只列一次：符合條件的截止日裡最早的那一個，並寫出它是到期日還是階段截止。"""
    cur.execute(
        "SELECT c.id, c.title, d.on_date AS due_date, d.kind AS due_kind, b.id AS board_id, b.title AS board_title, l.title AS list_title "
        "FROM (SELECT DISTINCT ON (card_id) card_id, kind, on_date FROM card_deadlines "
        f"      WHERE NOT achieved AND {condition} ORDER BY card_id, on_date, kind) d "
        "JOIN cards c ON c.id = d.card_id JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id WHERE NOT c.done "
        "ORDER BY d.on_date, c.id LIMIT %s",
        (*params, LIST_LIMIT),
    )
    rows = [dict(row) for row in cur.fetchall()]
    names = _live_cards(cur, {row["id"] for row in rows})
    return [
        {
            "cardId": row["id"], "title": row["title"], "boardId": row["board_id"], "boardTitle": row["board_title"], "listTitle": row["list_title"],
            "dueDate": row["due_date"].isoformat(), "dueKind": row["due_kind"], "dueLabel": DEADLINE_LABELS.get(row["due_kind"], "到期"),
            "members": names[row["id"]]["members"], "exists": True,
            **({"daysOverdue": (reference - row["due_date"]).days} if reference else {}),
        }
        for row in rows
    ]


# ── 快照的保存與讀取 ──────────────────────────────────────────────────────

def save_snapshot(month: date, payload: dict, generated_by: str, overwrite: bool) -> bool:
    """overwrite=True（管理部按「重新整理」）覆蓋並把次數加一；False（每月自動整理）只建立還沒有的月份。回傳有沒有寫入。"""
    with transaction() as conn:
        cur = cursor(conn)
        if overwrite:
            cur.execute(
                "INSERT INTO monthly_snapshots (month, payload, generated_by) VALUES (%s, %s, %s) "
                "ON CONFLICT (month) DO UPDATE SET payload = EXCLUDED.payload, generated_by = EXCLUDED.generated_by, "
                "generated_at = now(), refresh_count = monthly_snapshots.refresh_count + 1",
                (month, psycopg2.extras.Json(payload), generated_by),
            )
            return True
        cur.execute(
            "INSERT INTO monthly_snapshots (month, payload, generated_by) VALUES (%s, %s, %s) ON CONFLICT (month) DO NOTHING",
            (month, psycopg2.extras.Json(payload), generated_by),
        )
        return cur.rowcount == 1


def load_snapshot(month: date) -> dict | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT payload, generated_at, generated_by, refresh_count FROM monthly_snapshots WHERE month = %s", (month,))
        row = cur.fetchone()
    if not row:
        return None
    return {
        "generatedAt": row["generated_at"].isoformat(), "generatedBy": row["generated_by"],
        "generatedByName": (row["payload"] or {}).get("generatedByName") or row["generated_by"],
        "auto": row["generated_by"] == "system", "refreshCount": row["refresh_count"], "data": row["payload"],
    }


def list_months() -> list[dict]:
    """有歷史紀錄的月份（最早有紀錄的那個月到本月，新的在前）與各月快照的整理狀態。"""
    tz = config.history_timezone
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT date_trunc('month', min(occurred_at) AT TIME ZONE %s)::date AS first_month, "
            "date_trunc('month', now() AT TIME ZONE %s)::date AS this_month FROM history_events",
            (tz, tz),
        )
        span = cur.fetchone()
        cur.execute("SELECT month, generated_at, generated_by, refresh_count FROM monthly_snapshots")
        snapshots = {row["month"]: row for row in cur.fetchall()}
    this_month = span["this_month"]
    first = span["first_month"] or this_month
    months, cursor_month = [], this_month
    while cursor_month >= first:
        months.append(cursor_month)
        cursor_month = previous_month(cursor_month)
    for month in snapshots:  # 有快照但不在範圍內的月份（例如紀錄被清理過）也列出來
        if month not in months and month <= this_month:
            months.append(month)
    months.sort(reverse=True)
    return [
        {
            "month": month_key(month), "isCurrent": month == this_month, "hasSnapshot": month in snapshots,
            "generatedAt": snapshots[month]["generated_at"].isoformat() if month in snapshots else None,
            "generatedBy": snapshots[month]["generated_by"] if month in snapshots else None,
        }
        for month in months
    ]


def month_has_history(month: date) -> bool:
    tz = config.history_timezone
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM history_events WHERE occurred_at >= (%s::date)::timestamp AT TIME ZONE %s "
            "AND occurred_at < ((%s::date + interval '1 month')::date)::timestamp AT TIME ZONE %s) AS found",
            (month, tz, month, tz),
        )
        return bool(cur.fetchone()["found"])


def auto_generate_previous() -> str | None:
    """每月自動整理：上個月還沒有快照、而且上個月真的有歷史紀錄，就整理一份（generated_by＝system）。回傳整理的月份。"""
    month = previous_month(current_month())
    if load_snapshot(month) is not None or not month_has_history(month):
        return None
    if save_snapshot(month, build_snapshot(month), "system", overwrite=False):
        return month_key(month)
    return None
