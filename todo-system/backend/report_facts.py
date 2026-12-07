"""月報草稿的「依據」：把某個月整理成「每張卡片一份紀錄摘要」（facts）。

這是純資料整理（不經過 LLM）。每張本月有動靜的卡片一份，內容是它本月的紀錄逐行寫出來，來源有兩個：
  * 目前的卡片資料：同事在卡片上的**留言**（連同內容，是專案進度與完成事項最主要的來源）、被勾完成的**待辦項目**、
    本月標示完成的卡片、卡片說明。這些直接讀現在的資料表，所以**歷史紀錄功能上線以前**寫的留言一樣看得到
    （歷史紀錄只從上線那天開始記，只靠它會漏掉更早的內容）；已刪除的留言不算。
  * 歷史紀錄：移到哪個列表、改到期日、改標題、改描述、加附件、需求更新…（留言與待辦勾選不從這裡取，避免重複）。
facts 同時有兩個用途：
  * 餵給 LLM（分段整理）——LLM 只看到這些文字，不會連到資料庫；
  * 草稿裡每一段的「依據」——審查時點開就能看到是根據哪張卡片、哪幾則留言寫的，被問到「這句話哪來的」答得出來。
卡片編號 C<id> 就是依據的代號。紀錄與卡片標題都是別人打的字，之後交給 LLM 時一律當資料、不當指令（見 report_pipeline.py）。
"""

import re
from datetime import date

from .config import config
from .database import cursor, transaction

# 從歷史紀錄取的動作（留言與待辦勾選改由目前的資料表取，所以不在這裡）。
FACT_ACTIONS = (
    "card_created", "source_created", "source_updated", "card_done", "card_undone", "card_moved", "due_changed", "title_changed",
    "description_changed", "attachment_added",
)
MAX_FACTS = 150
MAX_LINES = 40
MAX_LINE = 400
MAX_BODY = 1200  # 一則留言最多取幾個字（留言就是進度，不能切太短）
MAX_DESCRIPTION = 300

_BULLET = re.compile(r"(?m)^[ \t]*(?:[-*•]|\d{1,2}[.)])[ \t]+")


def tidy(text: str, limit: int) -> str:
    """留言多半是 Markdown 清單：拿掉行首的清單符號、把換行換成「 / 」，一則留言變成一行，再截到 limit 字。"""
    text = _BULLET.sub("", str(text or "").replace("\r", "")).strip()
    return re.sub(r"[ \t]*\n[ \t\n]*", " / ", text)[:limit]


def _day(value: str) -> str:
    return f"{int(value[5:7])}/{int(value[8:10])}"


def _event_line(event: dict) -> str:
    who = event["actor_name"] or event["actor_username"]
    action, changes = event["action"], event["changes"] or []
    after = next((change.get("after", "") for change in changes if "after" in change), "")
    if action == "description_changed":
        return f"{_day(event['day'])} {who} 更新描述：{tidy(after, MAX_BODY)}"
    if action == "card_done":
        return f"{_day(event['day'])} {who} 標示完成"
    if action == "card_undone":
        return f"{_day(event['day'])} {who} 取消完成"
    return f"{_day(event['day'])} {who} {event['summary']}"[:MAX_LINE]


def _window(column: str) -> str:
    """這個月（依設定時區）的範圍條件；參數順序固定是 (月初, 時區, 月初, 時區)。"""
    return f"{column} >= (%s::date)::timestamp AT TIME ZONE %s AND {column} < ((%s::date + interval '1 month')::date)::timestamp AT TIME ZONE %s"


def build(month: date, snapshot: dict) -> dict:
    """回傳 {"C12": {...}}：每張卡片本月的紀錄摘要。snapshot 是這個月的月度摘要快照內容（用它補上逾期與下月到期的卡片）。"""
    tz = config.history_timezone
    window = (month, tz, month, tz)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        entries: dict[int, list[tuple]] = {}  # card_id -> [(發生時間, 一行文字)]
        gone: dict[int, dict] = {}  # 已經被刪掉的卡片：只能靠歷史紀錄裡當時的標題與看板
        stats: dict[int, dict] = {}
        done_logged: set[int] = set()

        def add(card_id: int, when, text: str) -> None:
            entries.setdefault(card_id, []).append((when, text))

        def stat(card_id: int) -> dict:
            return stats.setdefault(card_id, {"comments": 0, "itemsDone": 0, "done": False})

        cur.execute(
            "SELECT id, action, card_id, board_title, card_title, actor_username, actor_name, summary, changes, occurred_at, "
            f"to_char(occurred_at AT TIME ZONE %s, 'YYYY-MM-DD') AS day FROM history_events WHERE {_window('occurred_at')} "
            "AND card_id IS NOT NULL AND action = ANY(%s) ORDER BY id",
            (tz, *window, list(FACT_ACTIONS)),
        )
        for event in cur.fetchall():
            event = dict(event)
            gone[event["card_id"]] = {"title": event["card_title"], "board": event["board_title"]}
            add(event["card_id"], event["occurred_at"], _event_line(event))
            if event["action"] == "card_done":
                done_logged.add(event["card_id"])
                stat(event["card_id"])["done"] = True

        cur.execute(
            "SELECT card_id, author_username, author_name, body, parent_id, edited_at, created_at, "
            f"to_char(created_at AT TIME ZONE %s, 'YYYY-MM-DD') AS day FROM comments WHERE {_window('created_at')} ORDER BY created_at, id",
            (tz, *window),
        )
        for row in cur.fetchall():
            who = row["author_name"] or row["author_username"]
            verb = "回覆" if row["parent_id"] else "留言"
            add(row["card_id"], row["created_at"], f"{_day(row['day'])} {who} {verb}{'（已編輯）' if row['edited_at'] else ''}：{tidy(row['body'], MAX_BODY)}")
            stat(row["card_id"])["comments"] += 1

        cur.execute(
            "SELECT cl.card_id, cl.title AS checklist, ci.text, ci.done_at, "
            f"to_char(ci.done_at AT TIME ZONE %s, 'YYYY-MM-DD') AS day FROM checklist_items ci JOIN checklists cl ON cl.id = ci.checklist_id "
            f"WHERE ci.done AND {_window('ci.done_at')} ORDER BY ci.done_at, ci.id",
            (tz, *window),
        )
        for row in cur.fetchall():
            add(row["card_id"], row["done_at"], f"{_day(row['day'])} 完成待辦（{tidy(row['checklist'], 40)}）：{tidy(row['text'], MAX_LINE)}")
            stat(row["card_id"])["itemsDone"] += 1

        # 本月標示完成的卡片（歷史紀錄沒記到的也補上；done_at 是 migration 0005 之後才有）。
        cur.execute(
            "SELECT id, done_at, to_char(done_at AT TIME ZONE %s, 'YYYY-MM-DD') AS day FROM cards "
            f"WHERE done AND {_window('done_at')}",
            (tz, *window),
        )
        done_days: dict[int, str] = {}
        for row in cur.fetchall():
            done_days[row["id"]] = row["day"]
            stat(row["id"])["done"] = True
            if row["id"] not in done_logged:
                add(row["id"], row["done_at"], f"{_day(row['day'])} 標示完成")

        # 快照裡的完成日期（歷史紀錄）與逾期、下月到期的卡片
        for card in snapshot.get("completedCards", []):
            done_days.setdefault(card["cardId"], card["doneDate"])
            stat(card["cardId"])["done"] = True
        extras: dict[int, list[str]] = {}
        for key, label in (("overdueCards", "整理當下已逾期"), ("upcomingCards", "下個月到期")):
            for card in snapshot.get(key, []):
                extra = f"，已逾期 {card['daysOverdue']} 天" if key == "overdueCards" else ""
                extras.setdefault(card["cardId"], []).append(f"{card.get('dueLabel', '到期')}日 {card['dueDate']}（{label}、尚未完成{extra}）")
                gone.setdefault(card["cardId"], {"title": card["title"], "board": card["boardTitle"]})

        card_ids = set(entries) | set(extras)
        live = _live_cards(cur, card_ids)

    facts: dict[str, dict] = {}
    for card_id in card_ids:
        current = live.get(card_id)
        old = gone.get(card_id, {"title": "", "board": ""})
        lines = [text for _, text in sorted(entries.get(card_id, []), key=lambda entry: entry[0])]
        records = len(lines)
        lines += extras.get(card_id, [])
        if len(lines) > MAX_LINES:
            skipped = len(lines) - (MAX_LINES - 1)
            lines = lines[:3] + [f"…（中間省略 {skipped} 筆）"] + lines[-(MAX_LINES - 4):]
        done_this_month = stats.get(card_id, {}).get("done", False)
        if done_this_month:
            state = f"本月完成（{_day(done_days[card_id])}）" if card_id in done_days else "本月完成"
        elif current and current["done"]:
            state = "已完成（先前）"
        else:
            state = "進行中"
        facts[f"C{card_id}"] = {
            "ref": f"C{card_id}", "cardId": card_id,
            "title": (current["title"] if current else old["title"]) or old["title"],
            "boardTitle": (current["board_title"] if current else old["board"]) or old["board"],
            "boardId": current["board_id"] if current else None,
            "listTitle": current["list_title"] if current else "",
            "exists": current is not None,
            "members": current["members"] if current else [],
            "state": state,
            "description": tidy(current["description"], MAX_DESCRIPTION) if current else "",
            "stats": {**stats.get(card_id, {"comments": 0, "itemsDone": 0, "done": False}), "records": records},
            "lines": lines,
            "_last": max((when for when, _ in entries.get(card_id, [])), default=None),
        }
    ordered = sorted(facts.values(), key=lambda fact: (fact["_last"] is not None, fact["_last"].timestamp() if fact["_last"] else 0, fact["cardId"]), reverse=True)
    for fact in ordered:
        fact.pop("_last", None)
    return {fact["ref"]: fact for fact in ordered[:MAX_FACTS]}


def _live_cards(cur, card_ids) -> dict[int, dict]:
    ids = sorted(card_ids)
    if not ids:
        return {}
    cur.execute(
        "SELECT c.id, c.title, c.description, c.done, b.id AS board_id, b.title AS board_title, l.title AS list_title "
        "FROM cards c JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id WHERE c.id = ANY(%s)",
        (ids,),
    )
    cards = {row["id"]: {**row, "members": []} for row in cur.fetchall()}
    cur.execute("SELECT card_id, display_name, username FROM card_members WHERE card_id = ANY(%s) ORDER BY added_at, username", (ids,))
    for row in cur.fetchall():
        if row["card_id"] in cards:
            cards[row["card_id"]]["members"].append(row["display_name"] or row["username"])
    return cards


def plain(text: str) -> str:
    """卡片、留言是別人打的字：把裡面長得像「資料區塊」分隔線的字樣換掉，免得有人用它提早結束資料區塊、在後面塞指令。"""
    return str(text).replace("<資料>", "〈資料〉").replace("</資料>", "〈/資料〉")


def prompt_block(fact: dict) -> str:
    """交給 LLM 的一張卡片：編號、標題、看板、現況、負責人，卡片說明（背景），再逐行列出本月的紀錄（留言就是進度）。"""
    head = f"[{fact['ref']}] 標題：{plain(fact['title'])}｜看板：{plain(fact['boardTitle'])}｜現況：{fact['state']}"
    if fact.get("members"):
        head += f"｜負責：{plain('、'.join(fact['members']))}"
    lines = [head]
    if fact.get("description"):
        lines.append(f"  （卡片說明，只是背景，不一定是本月的事）{plain(fact['description'])}")
    lines += [f"  - {plain(line)}" for line in fact["lines"]]
    return "\n".join(lines)


def numbers(facts: dict[str, dict]) -> str:
    """系統自己算的數字（LLM 不自己數）：從 facts 算，所以不受歷史紀錄從哪天才開始的影響。"""
    recorded = sum(1 for fact in facts.values() if fact["stats"]["records"])
    done = sum(1 for fact in facts.values() if fact["stats"]["done"])
    comments = sum(fact["stats"]["comments"] for fact in facts.values())
    items = sum(fact["stats"]["itemsDone"] for fact in facts.values())
    return f"本月有紀錄的卡片 {recorded} 張（其中標示完成 {done} 張）、同事的留言 {comments} 則、勾選完成的待辦項目 {items} 項。"
