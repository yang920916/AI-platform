"""需求提報系統的需求 → 看板卡片上的唯讀快照，以及「這次同步改了什麼」的白話摘要。

快照只放要顯示的內容（需求內容、往來回覆與回覆時間、附件清單），不放任何密鑰或內部路徑。
對方回傳的內容再怎麼奇怪都不會讓同步當掉：型別不對的欄位直接略過，過長的文字截斷。
"""

REQUEST_STATUS_SCHEDULED = "已列入排程"
# 需求處於這些狀態就要在看板有一張卡片（待排程＝排隊中、已列入排程＝已排上）；離開這些狀態只提醒，不動卡片。
SYNCED_STATUSES = ("待排程", REQUEST_STATUS_SCHEDULED)
_MAX_TEXT = 10000
_MAX_ITEMS = 200


def _text(value, limit: int = _MAX_TEXT) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _attachments(raw) -> list[dict]:
    result = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or _int(item.get("id")) is None:
            continue
        result.append(
            {
                "id": item["id"],
                "name": _text(item.get("name"), 255) or f"附件 {item['id']}",
                "size": _int(item.get("size")) or 0,
                "createdAt": _text(item.get("createdAt"), 40) or None,
            }
        )
        if len(result) >= _MAX_ITEMS:
            break
    return result


def to_snapshot(item: dict) -> dict | None:
    """回傳快照；缺少需求編號這種無法辨識的資料回傳 None（略過）。"""
    request_no = _text(item.get("requestNo"), 40)
    if not request_no:
        return None
    fields = []
    for entry in item.get("fields") if isinstance(item.get("fields"), list) else []:
        if isinstance(entry, dict) and _text(entry.get("label"), 60) and _text(entry.get("value")):
            fields.append({"label": _text(entry["label"], 60), "value": _text(entry["value"])})
    messages = []
    for message in item.get("messages") if isinstance(item.get("messages"), list) else []:
        if not isinstance(message, dict) or _int(message.get("id")) is None:
            continue
        messages.append(
            {
                "id": message["id"],
                "role": "admin" if message.get("role") == "admin" else "user",
                "author": _text(message.get("author"), 100),
                "body": _text(message.get("body")),
                "createdAt": _text(message.get("createdAt"), 40) or None,
                "attachments": _attachments(message.get("attachments")),
            }
        )
        if len(messages) >= _MAX_ITEMS:
            break
    return {
        "requestNo": request_no,
        "requestId": _int(item.get("requestId")),
        "title": _text(item.get("title"), 200) or request_no,
        "requester": _text(item.get("requester"), 100),
        "department": _text(item.get("department"), 100),
        "priority": _text(item.get("priority"), 20),
        "branch": _text(item.get("branch"), 20),
        "status": _text(item.get("status"), 40),
        "ownerUnit": _text(item.get("ownerUnit"), 100),
        "createdAt": _text(item.get("createdAt"), 40) or None,
        "scheduledAt": _text(item.get("scheduledAt"), 40) or None,
        "fields": fields,
        "messages": messages,
        "attachments": _attachments(item.get("attachments")),
    }


def _attachment_ids(snapshot: dict) -> set[int]:
    ids = {a["id"] for a in snapshot.get("attachments", [])}
    for message in snapshot.get("messages", []):
        ids.update(a["id"] for a in message.get("attachments", []))
    return ids


def describe_changes(old: dict, new: dict) -> list[str]:
    """這次同步讓卡片上的需求資訊有什麼不同（給活動紀錄用，讓使用者看得到每一個自動修改）。"""
    changes = []
    if old.get("status") != new.get("status"):
        changes.append(f"需求處理狀態由「{old.get('status') or '未知'}」變為「{new.get('status') or '未知'}」")
    new_messages = {m["id"] for m in new.get("messages", [])} - {m["id"] for m in old.get("messages", [])}
    if new_messages:
        changes.append(f"新增 {len(new_messages)} 則往來回覆")
    new_attachments = _attachment_ids(new) - _attachment_ids(old)
    if new_attachments:
        changes.append(f"新增 {len(new_attachments)} 個附件")
    if old.get("fields") != new.get("fields") or old.get("title") != new.get("title"):
        changes.append("提報內容有更新")
    if not changes:
        changes.append("需求資訊有更新")
    return changes
