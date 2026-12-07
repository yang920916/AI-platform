import base64
import binascii
import re
from iam.config import AVATAR_DIR


def avatar_path(filename: str | None):
    """大頭照檔案的路徑（檔名不符合規則、或檔案不存在就是 None）。"""
    if filename and re.fullmatch(r"[0-9a-f-]+\.(jpg|png|webp)", filename):
        path = AVATAR_DIR / filename
        if path.is_file():
            return path
    return None


def avatar_version(filename: str | None) -> int | None:
    """大頭照的版本（檔案修改時間，秒）：更換照片就會變，下游系統用它判斷要不要重新取得。沒有大頭照是 None。"""
    path = avatar_path(filename)
    return int(path.stat().st_mtime) if path else None


def delete_avatar_file(filename: str | None):
    if filename and re.fullmatch(r"[0-9a-f-]+\.(jpg|png|webp)", filename):
        path = AVATAR_DIR / filename
        if path.is_file():
            path.unlink()


def save_avatar_file(user_id: str, data_url: str) -> str:
    header, separator, encoded = data_url.partition(",")
    media_types = {
        "data:image/jpeg;base64": ("jpg", (b"\xff\xd8\xff",)),
        "data:image/png;base64": ("png", (b"\x89PNG\r\n\x1a\n",)),
        "data:image/webp;base64": ("webp", (b"RIFF",)),
    }
    if not separator or header not in media_types:
        raise ValueError("只支援 JPG、PNG 或 WebP 圖片。")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("圖片資料格式不正確。") from exc
    if not content or len(content) > 2 * 1024 * 1024:
        raise ValueError("圖片不可超過 2 MB。")
    extension, signatures = media_types[header]
    if extension == "webp":
        valid_signature = content.startswith(b"RIFF") and content[8:12] == b"WEBP"
    else:
        valid_signature = any(content.startswith(signature) for signature in signatures)
    if not valid_signature:
        raise ValueError("圖片內容與檔案格式不符。")
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{user_id}.{extension}"
    (AVATAR_DIR / filename).write_bytes(content)
    return filename
