"""下游系統自動寫進行事曆的備忘錄（目前：管理部 TODO 卡片的到期日）。

下游系統每次送來「它希望出現在行事曆的完整清單」，這裡整批對帳：沒有的新增、內容不同的更新、
清單裡不再出現的移除（只動這個系統自己建立的項目，絕不碰使用者自己的行事曆）。整批對帳讓同步
可以重送、可以在中斷後自己補上，不會因為漏掉某一次通知就永遠對不起來。

這些項目是「個人備忘錄」（只有本人看得到、整天、到期日＝那一天），所以工具間首頁的「今日事項」與「行程總覽」
直接就會列出來，到期日當天與逾期後也會依既有的規則在通知中心提醒。正本在下游系統：使用者在
行事曆裡只能看，不能改或刪（見 calendar_service.user_can_modify_event）。
"""

from datetime import date, datetime, time as time_of_day
from typing import Any

from iam.calendar_service import EVENT_TITLE_MAX_LENGTH, delete_calendar_event_notifications
from iam.db import db
from iam.oauth_clients import notification_target_path_is_safe
from iam.security import utc_now

MAX_ENTRIES = 5000
MAX_REF_LENGTH = 200
MAX_PATH_LENGTH = 500
SOURCE_TAG = "blue"


def parse_entries(raw: Any) -> list[dict]:
    """檢查並整理下游系統送來的清單；有任何一筆不合格就整批拒絕（ValueError，訊息給呼叫端看）。"""
    if not isinstance(raw, list):
        raise ValueError("entries 必須是清單")
    if len(raw) > MAX_ENTRIES:
        raise ValueError(f"一次最多 {MAX_ENTRIES} 筆")
    entries, seen = [], set()
    for position, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {position} 筆格式不正確")
        ref = str(item.get("ref") or "").strip()
        username = str(item.get("username") or "").strip().lower()
        title = " ".join(str(item.get("title") or "").split())
        path = str(item.get("path") or "").strip() or None
        if not ref or len(ref) > MAX_REF_LENGTH:
            raise ValueError(f"第 {position} 筆的 ref 必須是 1～{MAX_REF_LENGTH} 字")
        if ref in seen:
            raise ValueError(f"ref 重複：{ref}")
        seen.add(ref)
        if not username or len(username) > 100:
            raise ValueError(f"第 {position} 筆的 username 不正確")
        if not title:
            raise ValueError(f"第 {position} 筆沒有標題")
        try:
            due = date.fromisoformat(str(item.get("date") or ""))
        except ValueError:
            raise ValueError(f"第 {position} 筆的日期格式不正確（要 YYYY-MM-DD）") from None
        if not isinstance(item.get("done", False), bool):
            raise ValueError(f"第 {position} 筆的 done 必須是 true 或 false")
        if path and (len(path) > MAX_PATH_LENGTH or not notification_target_path_is_safe(path)):
            raise ValueError(f"第 {position} 筆的 path 必須是安全的相對路徑")
        if len(title) > EVENT_TITLE_MAX_LENGTH:
            title = title[: EVENT_TITLE_MAX_LENGTH - 1] + "…"
        entries.append({"ref": ref, "username": username, "title": title, "date": due, "done": bool(item.get("done", False)), "path": path})
    return entries


def _day_bounds(day: date) -> tuple[int, int]:
    # 跟使用者自己建立備忘錄時一樣：當天 00:00 到 23:59（伺服器本地時間）。
    return (
        int(datetime.combine(day, time_of_day(0, 0)).timestamp()),
        int(datetime.combine(day, time_of_day(23, 59)).timestamp()),
    )


def sync_entries(client_id: str, source_label: str, entries: list[dict]) -> dict:
    """把 entries 整批對帳成這個系統在行事曆裡的備忘錄。回傳各動作的筆數與找不到帳號的使用者。

    帳號必須存在、啟用，而且在這個系統有角色（跟 /api/client-users 同一個範圍）；
    對不上的人略過並回報，不會讓整批失敗。"""
    usernames = sorted({entry["username"] for entry in entries})
    created = updated = removed = 0
    stale_notification_events: list[str] = []
    with db() as conn:
        user_ids: dict[str, str] = {}
        if usernames:
            for row in conn.execute(
                """
                SELECT users.id, lower(users.username) AS username
                FROM users
                WHERE lower(users.username) = ANY(?::text[])
                  AND users.active = 1 AND users.deleted_at IS NULL
                  AND EXISTS (SELECT 1 FROM user_roles WHERE user_roles.user_id = users.id AND user_roles.client_id = ?)
                """,
                (usernames, client_id),
            ).fetchall():
                user_ids[row["username"]] = str(row["id"])
        skipped = sorted({entry["username"] for entry in entries if entry["username"] not in user_ids})
        wanted = {entry["ref"]: entry for entry in entries if entry["username"] in user_ids}

        existing = {
            row["source_ref"]: row
            for row in conn.execute(
                "SELECT id, source_ref, owner_user_id, title, due_on, status, source_path FROM calendar_events WHERE source_client_id = ?",
                (client_id,),
            ).fetchall()
        }
        now = utc_now()
        description = f"自動從「{source_label}」建立。日期、標題與完成狀態以「{source_label}」為準，請到「{source_label}」修改。"

        for ref, entry in wanted.items():
            status = "completed" if entry["done"] else "in_progress"
            owner_id = user_ids[entry["username"]]
            row = existing.pop(ref, None)
            starts_at, ends_at = _day_bounds(entry["date"])
            if row is None:
                conn.execute(
                    """
                    INSERT INTO calendar_events(
                        owner_user_id, title, description, related_content, is_all_day, starts_at, ends_at,
                        visibility, department, tag, recurrence_group_id, status, due_on,
                        reminder_days_before, completed_at, entry_type, created_at, updated_at,
                        source_client_id, source_ref, source_label, source_path
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        owner_id, entry["title"], description, "", True, starts_at, ends_at,
                        "private", None, SOURCE_TAG, None, status, entry["date"],
                        None, now if status == "completed" else None, "memo", now, now,
                        client_id, ref, source_label, entry["path"],
                    ),
                )
                created += 1
                continue
            if (
                row["title"] == entry["title"] and row["due_on"] == entry["date"] and row["status"] == status
                and (row["source_path"] or None) == entry["path"] and str(row["owner_user_id"]) == owner_id
            ):
                continue
            conn.execute(
                """
                UPDATE calendar_events
                SET title=?, description=?, starts_at=?, ends_at=?, due_on=?, status=?,
                    completed_at=CASE WHEN ?='completed' THEN COALESCE(completed_at, ?) ELSE NULL END,
                    source_label=?, source_path=?, updated_at=?
                WHERE id=?
                """,
                (entry["title"], description, starts_at, ends_at, entry["date"], status, status, now,
                 source_label, entry["path"], now, row["id"]),
            )
            updated += 1
            if row["due_on"] != entry["date"] or row["status"] != status:
                stale_notification_events.append(str(row["id"]))

        for row in existing.values():  # 清單裡不再出現：卡片刪了、日期清掉了、成員移除了
            conn.execute("DELETE FROM calendar_events WHERE id = ?", (row["id"],))
            stale_notification_events.append(str(row["id"]))
            removed += 1
    # 到期日或完成狀態變了、或項目被移除：舊的提醒通知不再正確，清掉讓下一次輪詢依新狀態重建。
    delete_calendar_event_notifications(stale_notification_events)
    return {"created": created, "updated": updated, "removed": removed, "skipped": skipped}
