"""每日提醒的內容：誰今天需要注意哪些任務，以及整理成一則通知的文字。

收件人是任務負責人與專案負責人，每人只收到與自己有關的事項；沒有事項的人不會收到通知，
自己在偏好設定關掉「每日提醒」的人也不會收到（只影響他自己）。
每項任務只出現一次，歸在最緊急的原因底下：已逾期 → 今天到期 → 卡關 → 3 天內到期
（卡關又快到期的任務，在到期類別後面標「卡關」）。已完成的任務不提醒。
"""

from datetime import date

from .. import preferences
from ..config import config

CATEGORIES = ("overdue", "today", "blocked", "soon")
LABELS = {"overdue": "已逾期", "today": "今天到期", "blocked": "卡關", "soon": "3 天內到期"}

# IAM 通知的上限：標題 120 字、內文 1200 字（見 central-iam 的 /internal/notifications）。
TITLE_LIMIT = 120
MESSAGE_LIMIT = 1200
_TRAILER_ROOM = 60  # 留給「…另有 N 項」的空間


def classify(status: str, due: date | None, today: date) -> str | None:
    """這項任務今天要不要提醒、屬於哪一類（已完成或沒有理由提醒時回傳 None）。"""
    if status == "done":
        return None
    if due is not None and due < today:
        return "overdue"
    if due is not None and due == today:
        return "today"
    if status == "blocked":
        return "blocked"
    if due is not None and (due - today).days <= config.reminder_soon_days:
        return "soon"
    return None


def collect(cur, today: date) -> dict[str, list[dict]]:
    """帳號 → 需要注意的任務清單（已排好順序）。"""
    cur.execute(
        """
        SELECT t.id, t.title, t.status, t.due_date, pr.name AS project_name,
               oo.username AS owner_username, oo.display_name AS owner_name, po.username AS project_owner_username
          FROM tasks t
          JOIN projects pr ON pr.id = t.project_id
          LEFT JOIN people oo ON oo.id = t.owner_person_id
          LEFT JOIN people po ON po.id = pr.owner_person_id
         WHERE t.status <> 'done' AND (t.status = 'blocked' OR t.due_date <= %s::date + %s::integer)
         ORDER BY t.due_date NULLS LAST, t.seq
        """,
        (today, config.reminder_soon_days),
    )
    by_user: dict[str, list[dict]] = {}
    for row in cur.fetchall():
        category = classify(row["status"], row["due_date"], today)
        if category is None:
            continue
        item = {
            "id": str(row["id"]), "title": row["title"], "project": row["project_name"], "category": category,
            "blocked": row["status"] == "blocked", "due": row["due_date"], "owner_name": row["owner_name"] or "",
            "days": (today - row["due_date"]).days if row["due_date"] else None,
        }
        for username in {row["owner_username"], row["project_owner_username"]} - {None}:
            by_user.setdefault(username, []).append({**item, "mine": username == row["owner_username"]})
    for username in preferences.opted_out_of_daily_reminder(cur, list(by_user)):  # 自己在偏好設定關掉每日提醒的人
        del by_user[username]
    for items in by_user.values():
        items.sort(key=lambda i: (CATEGORIES.index(i["category"]), i["due"] or date.max, i["title"]))
    return by_user


def counts(items: list[dict]) -> dict[str, int]:
    return {category: sum(1 for i in items if i["category"] == category) for category in CATEGORIES if any(i["category"] == category for i in items)}


def _line(item: dict) -> str:
    parts = [f"• {item['title']}（{item['project']}）"]
    if item["category"] == "overdue":
        parts.append(f"逾期 {item['days']} 天")
    elif item["category"] == "today":
        parts.append("今天到期")
    elif item["category"] == "soon":
        parts.append(f"{-item['days']} 天後到期（{item['due']:%m/%d}）")
    else:
        parts.append("卡關")
    if item["blocked"] and item["category"] != "blocked":
        parts.append("卡關")
    if not item["mine"]:
        parts.append(f"負責人：{item['owner_name'] or '未指派'}")
    return "｜".join(parts)


def build(items: list[dict]) -> tuple[str, str, str]:
    """整理成一則通知：(標題, 內文, 點進去要開的路徑)。內文太長時截斷並標出還有幾項。
    items 要已經依類別排好（collect 的輸出）。"""
    summary = "・".join(f"{LABELS[category]} {n}" for category, n in counts(items).items())
    title = f"今日提醒：{len(items)} 項任務需要注意（{summary}）"[:TITLE_LIMIT]

    lines: list[str] = []
    shown, current = 0, None
    for item in items:
        addition = [f"【{LABELS[item['category']]}】"] if item["category"] != current else []
        addition.append(_line(item))
        if len("\n".join(lines + addition)) > MESSAGE_LIMIT - _TRAILER_ROOM:
            break
        lines.extend(addition)
        current, shown = item["category"], shown + 1
    if shown < len(items):
        lines.append(f"…另有 {len(items) - shown} 項，請到系統查看")
    target = f"/?task={items[0]['id']}" if len(items) == 1 else "/?attention=1"
    return title, "\n".join(lines)[:MESSAGE_LIMIT], target
