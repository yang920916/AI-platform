"""每日學習的「這次要學什麼」：把某段時間內新增或變動的內容整理成一張張卡片的紀錄（含留言、新增或修改的待辦項目、勾完成的待辦、新增的附件文字），
每一行前面都有一個代號（[c5]＝留言、[d12]＝卡片說明、[i7]＝待辦項目、[a3]＝附件），LLM 整理出的每一條知識都要附上代號，
代號就是這條知識的「來源」：沒有來源的知識會被丟掉。純資料整理，不經過 LLM；卡片、留言、附件裡的字都只是資料，不是指令。

範圍：window_start 為空＝從頭（初次學習）；否則是 [window_start, window_end)。被排除的看板整個不看。已經學過的附件（內容雜湊沒變）不再學。
"""

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from . import attachment_text, knowledge_store, report_facts
from .changes.card_dates import describe as describe_date
from .config import config
from .database import cursor, transaction

HISTORY_ACTIONS = ("card_created", "source_created", "source_updated", "card_done", "card_undone", "card_moved", "due_changed", "title_changed", "description_changed")
# 待辦項目的新增與修改（寫在歷史紀錄的 item_added／item_edited）：項目「現在」的文字與完成狀態直接讀 checklist_items，
# 新增後又刪掉的不算；沒勾完成的新待辦也是「待處理的事」，要學。
ITEM_ACTIONS = ("item_added", "item_edited")
MAX_COMMENT = 1500
MAX_DESCRIPTION = 3000
MAX_CARD_LINES = 60
ATTACHMENT_SLICE = 6000
CHUNK_CHARS = 9000
MENTION = re.compile(r"@\[([^\]\n]{1,60})\]\(u:[A-Za-z0-9._@-]{1,100}\)")


@dataclass
class Unit:
    """一張卡片（或一段附件文字）的紀錄，連同這段文字裡出現的代號各對應什麼來源。"""

    board: str
    text: str
    refs: dict[str, dict]
    card_id: int | None = None


@dataclass
class Gathered:
    units: list[Unit] = field(default_factory=list)
    cards: int = 0
    comments: int = 0
    attachments: int = 0
    # 這段時間「有動靜」的卡片有幾張、其中幾張在排除的看板、幾張只有新增（沒有說明、留言可學）：
    # 沒學到東西時，學習紀錄要能說清楚是真的沒有新內容，還是被排除、被略過。
    touched: int = 0
    excluded: int = 0
    thin: int = 0
    # (附件編號, 檔名, 原因)：這次沒學的附件，要寫進學習紀錄
    skipped_attachments: list[tuple[int, str, str]] = field(default_factory=list)
    # (附件編號, 內容雜湊, 字數)：學完才記進「已學過」，失敗的話下次還會再學
    learned_attachments: list[tuple[int, str, int]] = field(default_factory=list)
    truncated_attachments: list[str] = field(default_factory=list)


def mentions_to_names(text: str) -> str:
    return MENTION.sub(lambda match: f"@{match.group(1)}", text)


def _tidy(text: str, limit: int) -> str:
    return report_facts.tidy(mentions_to_names(text), limit)


def _window(column: str, start: datetime | None, end: datetime) -> tuple[str, list]:
    if start is None:
        return f"{column} < %s", [end]
    return f"{column} >= %s AND {column} < %s", [start, end]


def _day(value: datetime) -> str:
    local = value.astimezone(ZoneInfo(config.history_timezone))
    return f"{local.month}/{local.day}"


def _slice_text(text: str) -> list[str]:
    parts, current = [], ""
    for paragraph in text.split("\n"):
        if len(current) + len(paragraph) + 1 > ATTACHMENT_SLICE and current:
            parts.append(current)
            current = ""
        while len(paragraph) > ATTACHMENT_SLICE:
            parts.append(paragraph[:ATTACHMENT_SLICE])
            paragraph = paragraph[ATTACHMENT_SLICE:]
        current += paragraph + "\n"
    if current.strip():
        parts.append(current)
    return parts


def gather(window_start: datetime | None, window_end: datetime, excluded_board_ids: list[int], *, progress=None) -> Gathered:
    result = Gathered()
    excluded = list(excluded_board_ids)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        card_ids: set[int] = set()

        def collect(sql: str, params: list) -> None:
            cur.execute(sql, params)
            card_ids.update(row["card_id"] for row in cur.fetchall())

        clause, params = _window("created_at", window_start, window_end)
        collect(f"SELECT DISTINCT card_id FROM comments WHERE {clause}", params)
        clause, params = _window("ci.done_at", window_start, window_end)
        collect(f"SELECT DISTINCT cl.card_id FROM checklist_items ci JOIN checklists cl ON cl.id = ci.checklist_id WHERE ci.done AND {clause}", params)
        clause, params = _window("done_at", window_start, window_end)
        collect(f"SELECT id AS card_id FROM cards WHERE done AND {clause}", params)
        clause, params = _window("occurred_at", window_start, window_end)
        collect(f"SELECT DISTINCT card_id FROM history_events WHERE card_id IS NOT NULL AND action = ANY(%s) AND {clause}", [list(HISTORY_ACTIONS), *params])
        clause, params = _window("h.occurred_at", window_start, window_end)
        collect(
            "SELECT DISTINCT cl.card_id FROM history_events h JOIN checklist_items ci ON ci.id = h.entity_id JOIN checklists cl ON cl.id = ci.checklist_id "
            f"WHERE h.action = ANY(%s) AND {clause}", [list(ITEM_ACTIONS), *params],
        )
        clause, params = _window("created_at", window_start, window_end)
        collect(f"SELECT DISTINCT card_id FROM attachments WHERE {clause}", params)
        if window_start is None:  # 初次學習：每張有說明的卡片都看
            collect("SELECT id AS card_id FROM cards WHERE description <> ''", [])

        result.touched = len(card_ids)
        if not card_ids:
            return result
        cur.execute(
            "SELECT c.id, c.title, c.description, c.done, c.done_at, c.due_date, b.id AS board_id, b.title AS board_title, l.title AS list_title "
            "FROM cards c JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id WHERE c.id = ANY(%s) AND NOT (b.id = ANY(%s)) ORDER BY c.id",
            (sorted(card_ids), excluded),
        )
        cards = {row["id"]: dict(row) for row in cur.fetchall()}
        ids = sorted(cards)
        result.excluded = len(card_ids) - len(ids)
        if not ids:
            return result

        cur.execute("SELECT cl.card_id, l.name FROM card_labels cl JOIN labels l ON l.id = cl.label_id WHERE cl.card_id = ANY(%s) ORDER BY l.name", (ids,))
        labels: dict[int, list[str]] = {}
        for row in cur.fetchall():
            labels.setdefault(row["card_id"], []).append(row["name"])
        cur.execute("SELECT card_id, display_name, username FROM card_members WHERE card_id = ANY(%s) ORDER BY added_at, username", (ids,))
        members: dict[int, list[str]] = {}
        for row in cur.fetchall():
            members.setdefault(row["card_id"], []).append(row["display_name"] or row["username"])

        cur.execute("SELECT card_id, kind, label, on_date, note, achieved_at FROM card_dates WHERE card_id = ANY(%s) ORDER BY on_date, id", (ids,))
        other_dates: dict[int, list[str]] = {}
        for row in cur.fetchall():
            text = describe_date(row["kind"], row["label"], row["on_date"], row["note"]) + ("（已達成）" if row["achieved_at"] else "")
            other_dates.setdefault(row["card_id"], []).append(text)

        # 每筆是 (時間, 代號, 文字, 有沒有實質內容)：只有「新增了卡片」這類紀錄、沒有說明也沒有留言的卡片沒有東西可學。
        events: dict[int, list[tuple]] = {card_id: [] for card_id in ids}
        clause, params = _window("created_at", window_start, window_end)
        cur.execute(
            f"SELECT id, card_id, author_name, author_username, body, created_at FROM comments WHERE card_id = ANY(%s) AND {clause} ORDER BY created_at, id", [ids, *params],
        )
        for row in cur.fetchall():
            tag = f"c{row['id']}"
            events[row["card_id"]].append((row["created_at"], tag, f"{_day(row['created_at'])} {row['author_name'] or row['author_username']} 留言：{_tidy(row['body'], MAX_COMMENT)}", True))
            result.comments += 1
        # 待辦項目：這段時間新增或修改的（沒勾完成的也算，它們是「待處理的事」），再加上這段時間勾完成的；同一項只出一行。
        # 文字與完成與否讀項目現在的樣子，新增後又刪掉的項目不會出現。
        clause, params = _window("h.occurred_at", window_start, window_end)
        cur.execute(
            "SELECT ci.id, cl.card_id, cl.title AS checklist, ci.text, ci.done, "
            "min(h.occurred_at) FILTER (WHERE h.action = 'item_added') AS added_at, max(h.occurred_at) AS touched_at "
            "FROM history_events h JOIN checklist_items ci ON ci.id = h.entity_id JOIN checklists cl ON cl.id = ci.checklist_id "
            f"WHERE cl.card_id = ANY(%s) AND h.action = ANY(%s) AND {clause} "
            "GROUP BY ci.id, cl.card_id, cl.title, ci.text, ci.done ORDER BY ci.id", [ids, list(ITEM_ACTIONS), *params],
        )
        item_lines: dict[int, tuple] = {}
        for row in cur.fetchall():
            when = row["added_at"] or row["touched_at"]
            verb, state = ("新增" if row["added_at"] else "修改"), ("已完成" if row["done"] else "尚未完成")
            item_lines[row["id"]] = (row["card_id"], when, f"{_day(when)} {verb}待辦（{_tidy(row['checklist'], 40)}）：{_tidy(row['text'], 300)}（{state}）")
        clause, params = _window("ci.done_at", window_start, window_end)
        cur.execute(
            f"SELECT ci.id, cl.card_id, cl.title AS checklist, ci.text, ci.done_at FROM checklist_items ci JOIN checklists cl ON cl.id = ci.checklist_id "
            f"WHERE cl.card_id = ANY(%s) AND ci.done AND {clause} ORDER BY ci.done_at, ci.id", [ids, *params],
        )
        for row in cur.fetchall():
            item_lines.setdefault(
                row["id"], (row["card_id"], row["done_at"], f"{_day(row['done_at'])} 完成待辦（{_tidy(row['checklist'], 40)}）：{_tidy(row['text'], 300)}"),
            )
        for item_id, (card_id, when, text) in item_lines.items():
            events[card_id].append((when, f"i{item_id}", text, True))
        clause, params = _window("occurred_at", window_start, window_end)
        cur.execute(
            f"SELECT id, card_id, action, summary, occurred_at FROM history_events WHERE card_id = ANY(%s) AND action = ANY(%s) AND action <> 'description_changed' AND {clause} ORDER BY id",
            [ids, list(HISTORY_ACTIONS), *params],
        )
        for row in cur.fetchall():
            events[row["card_id"]].append((row["occurred_at"], "", f"{_day(row['occurred_at'])} {_tidy(row['summary'], 200)}", row["action"] not in ("card_created", "source_created")))

        clause, params = _window("created_at", window_start, window_end)
        cur.execute(f"SELECT id, card_id, filename, content_type, size, created_at FROM attachments WHERE card_id = ANY(%s) AND {clause} ORDER BY id", [ids, *params])
        attachment_rows = [dict(row) for row in cur.fetchall()]

    for card_id in ids:
        card = cards[card_id]
        lines = sorted(events[card_id], key=lambda event: event[0])
        has_description = bool(card["description"].strip())
        if not any(line[3] for line in lines) and not has_description and not any(row["card_id"] == card_id for row in attachment_rows):
            result.thin += 1
            continue
        refs: dict[str, dict] = {f"k{card_id}": {"t": "card", "id": card_id, "label": card["title"]}}
        header = f"[k{card_id}] 卡片：{report_facts.plain(card['title'])}｜看板：{report_facts.plain(card['board_title'])}｜列表：{report_facts.plain(card['list_title'])}"
        if labels.get(card_id):
            header += f"｜標籤：{report_facts.plain('、'.join(labels[card_id]))}"
        if members.get(card_id):
            header += f"｜負責：{report_facts.plain('、'.join(members[card_id]))}"
        header += "｜狀態：已完成" if card["done"] else "｜狀態：進行中"
        if card["due_date"]:
            header += f"｜到期日：{card['due_date'].isoformat()}"
        if other_dates.get(card_id):
            header += f"｜其他日期：{report_facts.plain('；'.join(other_dates[card_id]))}"
        body_lines = [header]
        if has_description:
            refs[f"d{card_id}"] = {"t": "card", "id": card_id, "label": card["title"]}
            body_lines.append(f"  [d{card_id}] 卡片說明：{report_facts.plain(_tidy(card['description'], MAX_DESCRIPTION))}")
        if len(lines) > MAX_CARD_LINES:
            lines = lines[:5] + [(None, "", f"…（中間省略 {len(lines) - MAX_CARD_LINES + 5} 筆）", False)] + lines[-(MAX_CARD_LINES - 6):]
        for _, tag, text, _substantive in lines:
            if tag.startswith("c"):
                refs[tag] = {"t": "comment", "id": int(tag[1:]), "card": card_id, "label": card["title"]}
            elif tag.startswith("i"):
                refs[tag] = {"t": "card", "id": card_id, "label": card["title"]}
            body_lines.append(f"  {f'[{tag}] ' if tag else ''}{report_facts.plain(text)}")
        result.units.append(Unit(card["board_title"], "\n".join(body_lines), refs, card_id))
        result.cards += 1

    total = len(attachment_rows)
    for number, row in enumerate(attachment_rows, start=1):
        if progress:
            progress(f"讀取附件（{number}/{total}）")
        card = cards.get(row["card_id"])
        if card is None:
            continue
        previous = knowledge_store.learned_attachment(row["id"])
        if row["size"] > config.max_upload_bytes:
            result.skipped_attachments.append((row["id"], row["filename"], "檔案太大，不學"))
            continue
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute("SELECT content FROM attachments WHERE id = %s", (row["id"],))
            found = cur.fetchone()
        if found is None:
            continue
        content = bytes(found["content"])
        sha = hashlib.sha256(content).hexdigest()
        if previous and previous["content_sha256"] == sha:
            continue  # 內容沒變，不重複學
        try:
            extracted = attachment_text.extract(row["filename"], content, row["content_type"])
        except attachment_text.AttachmentSkip as skip:
            result.skipped_attachments.append((row["id"], row["filename"], str(skip)))
            knowledge_store.record_attachment(row["id"], sha, "skipped", str(skip), 0, None)
            continue
        except Exception:  # 讀檔的任何意外都只算這個附件讀不出來，不讓整次學習失敗
            result.skipped_attachments.append((row["id"], row["filename"], "附件讀取時發生未預期的錯誤"))
            continue
        result.attachments += 1
        result.learned_attachments.append((row["id"], sha, len(extracted.text)))
        if extracted.truncated:
            result.truncated_attachments.append(row["filename"])
        source = {"t": "attachment", "id": row["id"], "card": row["card_id"], "name": row["filename"], "label": card["title"]}
        slices = _slice_text(extracted.text)
        for index, piece in enumerate(slices, start=1):
            title = f"[a{row['id']}] 附件《{report_facts.plain(row['filename'])}》（卡片：{report_facts.plain(card['title'])}｜看板：{report_facts.plain(card['board_title'])}）"
            if len(slices) > 1:
                title += f" 第 {index}/{len(slices)} 段"
            result.units.append(Unit(card["board_title"], f"{title}\n{report_facts.plain(piece)}", {f"a{row['id']}": source}, row["card_id"]))
    return result


def make_chunks(units: list[Unit]) -> list[list[Unit]]:
    """依看板分組，再依字數切成每段不超過 CHUNK_CHARS 的幾段（一張卡片、一段附件不拆開）。"""
    by_board: dict[str, list[Unit]] = {}
    for unit in units:
        by_board.setdefault(unit.board, []).append(unit)
    chunks: list[list[Unit]] = []
    for board_units in by_board.values():
        current, size = [], 0
        for unit in board_units:
            if current and size + len(unit.text) > CHUNK_CHARS:
                chunks.append(current)
                current, size = [], 0
            current.append(unit)
            size += len(unit.text)
        if current:
            chunks.append(current)
    return chunks
