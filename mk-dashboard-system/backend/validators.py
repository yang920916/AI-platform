"""輸入驗證與整理：把前端送來的資料轉成可以寫進資料庫的乾淨值。

所有錯誤都丟 ApiError（HTTP 422），訊息直接給使用者看，所以用白話。
資料庫的 CHECK 限制是最後一道防線；這裡先擋，才能給出清楚的訊息。
"""

import re
from datetime import date
from uuid import UUID

from .errors import ApiError

STATUSES = ("todo", "doing", "blocked", "done")
COMPANIES = ("", "示範", "範例", "跨公司")
PRIORITIES = ("", "緊急", "高", "一般")
BRANDS = ("示範", "範例")

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._@-]{0,99}$")


def text(value, label: str, *, max_len: int, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ApiError(f"{label}格式不正確")
    value = value.strip()
    if required and not value:
        raise ApiError(f"{label}不能空白")
    if len(value) > max_len:
        raise ApiError(f"{label}不能超過 {max_len} 個字")
    return value


def iso_date(value, label: str, *, required: bool = False) -> date | None:
    if value in (None, ""):
        if required:
            raise ApiError(f"{label}不能空白")
        return None
    if not isinstance(value, str):
        raise ApiError(f"{label}格式不正確")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ApiError(f"{label}不是有效的日期（需為 YYYY-MM-DD）") from None


def uuid_str(value, label: str = "識別碼") -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise ApiError(f"{label}格式不正確") from None


def username(value, label: str = "公司帳號", *, required: bool = True) -> str:
    cleaned = text(value, label, max_len=100, required=required).lower()
    if cleaned and not _USERNAME_RE.fullmatch(cleaned):
        raise ApiError(f"{label}只能包含英文字母、數字與 . _ @ -")
    return cleaned


def integer(value, label: str, *, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ApiError(f"{label}格式不正確")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ApiError(f"{label}必須是數字") from None
    if number != int(number):
        raise ApiError(f"{label}必須是整數")
    number = int(number)
    if number < low or number > high:
        raise ApiError(f"{label}需介於 {low} 到 {high}")
    return number


def choice(value, label: str, allowed: tuple[str, ...]) -> str:
    value = "" if value is None else value
    if value not in allowed:
        shown = "、".join(item or "（空白）" for item in allowed)
        raise ApiError(f"{label}只能是：{shown}")
    return value


def clean_agenda(items) -> list[dict]:
    if items is None:
        return []
    if not isinstance(items, list):
        raise ApiError("行程格式不正確")
    if len(items) > 500:
        raise ApiError("單一專案的行程不能超過 500 筆")
    cleaned = []
    for item in items:
        if not isinstance(item, dict):
            raise ApiError("行程格式不正確")
        event_time = text(item.get("time"), "行程時間", max_len=5)
        if event_time and not _TIME_RE.fullmatch(event_time):
            raise ApiError("行程時間需為 HH:MM")
        cleaned.append(
            {
                "event_date": iso_date(item.get("date"), "行程日期", required=True),
                "event_time": event_time,
                "title": text(item.get("title"), "行程名稱", max_len=120, required=True),
                "note": text(item.get("note"), "行程備註", max_len=300),
            }
        )
    return cleaned


def clean_project(data: dict) -> dict:
    start = iso_date(data.get("startDate"), "開始日期")
    end = iso_date(data.get("endDate"), "結束日期")
    if start and end and end < start:
        raise ApiError("結束日期不能早於開始日期")
    return {
        "name": text(data.get("name"), "專案名稱", max_len=120, required=True),
        "type": text(data.get("type"), "專案類型", max_len=40, required=True),
        "company": choice(data.get("company"), "公司", COMPANIES),
        "priority": choice(data.get("priority"), "優先等級", PRIORITIES),
        "owner_name": text(data.get("owner"), "專案負責人", max_len=40),
        "delivery_date": iso_date(data.get("deliveryDate"), "交付日期"),
        "start_date": start,
        "end_date": end,
        "location": text(data.get("location"), "地點", max_len=200),
        "description": text(data.get("description"), "專案說明", max_len=2000),
        "agenda": clean_agenda(data.get("agenda")),
    }


def clean_task(data: dict) -> dict:
    status = choice(data.get("status") or "todo", "狀態", STATUSES)
    progress = 100 if status == "done" else integer(data.get("progress", 0), "完成進度", low=0, high=100)
    return {
        "project_name": text(data.get("project"), "所屬專案", max_len=120, required=True),
        "title": text(data.get("title"), "任務名稱", max_len=200, required=True),
        "role": text(data.get("role"), "負責角色", max_len=40, required=True),
        "owner_name": text(data.get("owner"), "負責人", max_len=40),
        "status": status,
        "progress": progress,
        "due_date": iso_date(data.get("due"), "截止日"),
        "focus": text(data.get("focus"), "目前重點", max_len=2000),
    }


def clean_profile(data: dict) -> dict:
    work = data.get("work")
    if not isinstance(work, list) or len(work) > 40:
        raise ApiError("工作品項格式不正確（最多 40 項）")
    cleaned_work = []
    for item in work:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ApiError("工作品項格式不正確")
        label = text(item[0], "工作品項名稱", max_len=120, required=True)
        cleaned_work.append([label, integer(item[1], f"「{label}」的比例", low=0, high=100)])
    added = data.get("added") or []
    if not isinstance(added, list) or len(added) > 40:
        raise ApiError("交接新增職責格式不正確")
    brands = data.get("brands") or []
    if not isinstance(brands, list) or any(brand not in BRANDS for brand in brands):
        raise ApiError("負責事業體只能是：" + "、".join(BRANDS))
    color = text(data.get("color") or "#3157ed", "代表色", max_len=7)
    if not _COLOR_RE.fullmatch(color):
        raise ApiError("代表色需為 #RRGGBB")
    return {
        "name": text(data.get("name"), "姓名", max_len=40, required=True),
        "role": text(data.get("role"), "職務", max_len=60),
        "color": color.lower(),
        "work": cleaned_work,
        "added": [text(item, "交接新增職責", max_len=120, required=True) for item in added],
        "note": text(data.get("note"), "備註", max_len=300),
        "brands": list(dict.fromkeys(brands)),
    }
