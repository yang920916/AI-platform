"""個人背景：設定與上傳的圖片。全部以「本人」（session 的 username）為範圍，沒有任何函式接受別人的帳號。"""

import json

from .config import config
from .database import cursor, transaction
from .errors import ApiError
from .schemas import BackgroundSettings

# 第一次上傳圖片時把透明度設成這個值：照片 100% 會很搶眼，先淡一點，使用者再自己調。
FIRST_IMAGE_OPACITY = 70


def sniff_image(data: bytes) -> str | None:
    """由檔案開頭的位元組判斷圖片類型（不採用上傳者提供的 Content-Type）。SVG 一律不收：它可以夾帶腳本。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _public(settings: dict, image_version: int, has_image: bool) -> dict:
    """給畫面用的背景設定；補齊預設值，沒有圖片就不會是 image，並附上圖片版本（組圖片網址用）。"""
    merged = BackgroundSettings(**{k: v for k, v in settings.items() if k in BackgroundSettings.model_fields}).model_dump()
    if merged["kind"] == "image" and not has_image:
        merged["kind"] = "none"
    merged["imageVersion"] = image_version if has_image else None
    return merged


def load(username: str) -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT settings, image_version, (image IS NOT NULL) AS has_image FROM user_backgrounds WHERE username = %s",
            (username,),
        )
        row = cur.fetchone()
    if not row:
        return _public({}, 0, False)
    return _public(row["settings"] or {}, row["image_version"], row["has_image"])


def save_settings(username: str, settings: BackgroundSettings) -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT (image IS NOT NULL) AS has_image, image_version FROM user_backgrounds WHERE username = %s FOR UPDATE", (username,))
        row = cur.fetchone()
        has_image = bool(row and row["has_image"])
        if settings.kind == "image" and not has_image:
            raise ApiError("請先上傳圖片，再選擇「圖片」背景", 422)
        cur.execute(
            "INSERT INTO user_backgrounds (username, settings) VALUES (%s, %s) "
            "ON CONFLICT (username) DO UPDATE SET settings = EXCLUDED.settings, updated_at = now()",
            (username, json.dumps(settings.model_dump())),
        )
        version = row["image_version"] if row else 0
    return _public(settings.model_dump(), version, has_image)


def save_image(username: str, content: bytes) -> dict:
    if not content:
        raise ApiError("檔案是空的", 422)
    if len(content) > config.max_background_bytes:
        raise ApiError(f"圖片太大，上限 {config.max_background_bytes // (1024 * 1024)} MB", 413)
    content_type = sniff_image(content)
    if content_type is None:
        raise ApiError("只接受 JPG、PNG、WebP、GIF 圖片", 422)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT settings, (image IS NOT NULL) AS has_image FROM user_backgrounds WHERE username = %s FOR UPDATE", (username,))
        row = cur.fetchone()
        settings = BackgroundSettings(**{k: v for k, v in ((row["settings"] if row else None) or {}).items() if k in BackgroundSettings.model_fields})
        if settings.kind != "image":
            # 第一次改用圖片背景：先淡一點，免得照片太搶眼。
            settings = settings.model_copy(update={"kind": "image", "opacity": FIRST_IMAGE_OPACITY})
        cur.execute(
            "INSERT INTO user_backgrounds (username, settings, image, image_type, image_version) VALUES (%s, %s, %s, %s, 1) "
            "ON CONFLICT (username) DO UPDATE SET settings = EXCLUDED.settings, image = EXCLUDED.image, image_type = EXCLUDED.image_type, "
            "image_version = user_backgrounds.image_version + 1, updated_at = now() RETURNING image_version",
            (username, json.dumps(settings.model_dump()), content, content_type),
        )
        version = cur.fetchone()["image_version"]
    return _public(settings.model_dump(), version, True)


def delete_image(username: str) -> dict:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT settings, image_version FROM user_backgrounds WHERE username = %s FOR UPDATE", (username,))
        row = cur.fetchone()
        if not row:
            return _public({}, 0, False)
        settings = BackgroundSettings(**{k: v for k, v in (row["settings"] or {}).items() if k in BackgroundSettings.model_fields})
        if settings.kind == "image":
            settings = settings.model_copy(update={"kind": "none"})
        cur.execute(
            "UPDATE user_backgrounds SET image = NULL, image_type = NULL, settings = %s, updated_at = now() WHERE username = %s",
            (json.dumps(settings.model_dump()), username),
        )
    return _public(settings.model_dump(), row["image_version"], False)


def load_image(username: str) -> tuple[bytes, str, int] | None:
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute("SELECT image, image_type, image_version FROM user_backgrounds WHERE username = %s", (username,))
        row = cur.fetchone()
    if not row or row["image"] is None:
        return None
    return bytes(row["image"]), row["image_type"], row["image_version"]
