"""通知中心裡「行事曆到期／提醒」通知的連結。

到期提醒是中央 IAM 自己替行事曆項目建的通知（routes/notifications.py 的 ensure_calendar_notifications），
來源一律記在 IAM 名下、連結指向 IAM 自己的行事曆。但如果那個項目是下游系統（CRM、TODO…）同步進來的，
使用者要看的是來源系統那一筆，所以列表時改連回去：與首頁「行程總覽」（portal_schedule._item_url）、
行事曆項目頁（calendar_html 的 source_url）用同一個規則。

通知本身（來源、external_ref、target_path）都不動：去重與清理（calendar_service.delete_calendar_event_notifications）
都靠 external_ref，只有列表時算出來的 target_url 不同。來源系統還沒有登記公開入口、或項目不是同步來的，
就維持原本連到行事曆。
"""

from fastapi import Request

from iam.db import db
from iam.oauth_clients import notification_target_url

CALENDAR_NOTIFICATION_CATEGORIES = ("calendar_due", "calendar_reminder")


def calendar_event_id(notification) -> str | None:
    """external_ref 的格式是 calendar-{due|reminder}:{event_id}:{到期日}:{user_id}；不是行事曆通知就回 None。"""
    if notification["category"] not in CALENDAR_NOTIFICATION_CATEGORIES:
        return None
    parts = str(notification["external_ref"] or "").split(":")
    return parts[1] if len(parts) == 4 and parts[0].startswith("calendar-") else None


def source_links_for(notifications) -> dict[str, tuple[str, str]]:
    """這批通知對應的行事曆項目中，下游系統同步進來的：event_id → (來源系統 client_id, 來源系統內的路徑)。"""
    event_ids = sorted({event_id for notification in notifications if (event_id := calendar_event_id(notification))})
    if not event_ids:
        return {}
    with db() as conn:
        rows = conn.execute(
            "SELECT id, source_client_id, source_path FROM calendar_events "
            "WHERE id::text = ANY(?::text[]) AND source_client_id IS NOT NULL AND source_path IS NOT NULL",
            (event_ids,),
        ).fetchall()
    return {str(row["id"]): (row["source_client_id"], row["source_path"]) for row in rows}


def notification_link(request: Request, notification, source_links: dict[str, tuple[str, str]]) -> str | None:
    """通知列表要用的 target_url。"""
    source = source_links.get(calendar_event_id(notification) or "")
    if source:
        url = notification_target_url(request, *source)
        if url:
            return url
    return notification_target_url(request, notification["source_client_id"], notification["target_path"])
