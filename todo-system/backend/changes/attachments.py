import mimetypes
import re
from pathlib import PurePosixPath, PureWindowsPath

from ..errors import ApiError
from ..tx import log_activity, touch_card
from .lookup import get_card

# 瀏覽器可以直接顯示、而且不會在本系統網域執行腳本的類型。.html／.svg 這類檔案不在清單內，只能下載。
# Content-Type 一律由副檔名決定，不採用上傳者提供的值。
INLINE_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}
_CONTROL = re.compile(r"[\x00-\x1f\x7f\\/]")


def clean_filename(raw: str) -> str:
    """只留檔名（去掉任何路徑）、拿掉控制字元，最多 200 字。"""
    name = PureWindowsPath(PurePosixPath(raw or "").name).name.strip()
    name = _CONTROL.sub("", name).strip(" .")
    if not name:
        raise ApiError("請提供檔名", 422)
    if len(name) > 200:
        stem, dot, ext = name.rpartition(".")
        name = (stem[: 200 - len(ext) - 1] + "." + ext) if dot and len(ext) < 20 else name[:200]
    return name


def content_type_for(filename: str) -> str:
    suffix = PurePosixPath(filename).suffix.lower()
    return INLINE_TYPES.get(suffix) or mimetypes.guess_type(filename)[0] or "application/octet-stream"


def inline_type_for(filename: str) -> str | None:
    return INLINE_TYPES.get(PurePosixPath(filename).suffix.lower())


def add_attachment(cur, actor: dict, card_id: int, filename: str, content: bytes) -> int:
    get_card(cur, card_id)
    if not content:
        raise ApiError("檔案是空的", 422)
    cur.execute(
        "INSERT INTO attachments (card_id, filename, content_type, size, content, uploaded_by, uploaded_by_name) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (card_id, filename, content_type_for(filename), len(content), content, actor["username"], actor["name"]),
    )
    attachment_id = cur.fetchone()["id"]
    log_activity(cur, card_id, actor, "attachment_added", f"新增了附件「{filename}」", entity_id=attachment_id, entity_label=filename)
    touch_card(cur, card_id)
    return attachment_id


def delete_attachment(cur, actor: dict, attachment_id: int) -> int:
    cur.execute("SELECT card_id, filename FROM attachments WHERE id = %s", (attachment_id,))
    row = cur.fetchone()
    if not row:
        raise ApiError("找不到這個附件（可能已被刪除）", 404)
    cur.execute("DELETE FROM attachments WHERE id = %s", (attachment_id,))
    log_activity(
        cur, row["card_id"], actor, "attachment_removed", f"刪除了附件「{row['filename']}」",
        entity_id=attachment_id, entity_label=row["filename"],
    )
    touch_card(cur, row["card_id"])
    return row["card_id"]
