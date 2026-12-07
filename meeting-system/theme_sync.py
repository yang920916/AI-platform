import time

import httpx

# 淺色／深色的使用者偏好存在 central-iam 的帳號上（users.theme_preference，個人設定
# 頁選的，跨裝置同步）。會議系統跟 central-iam 是不同的 port，也就是不同的 origin，
# 瀏覽器的 localStorage 不會共用，所以這裡改用伺服器對伺服器的
# /api/client-user-theme（用會議系統自己的 client_id／client_secret）查出目前登入者
# 的偏好，頁面渲染時就帶上，不需要使用者在會議系統重選一次。
#
# 比照 maintenance.py：不要每個請求都同步呼叫 central-iam。每個使用者的查詢結果短時間
# 內直接沿用快取，central-iam 短暫連不上時沿用上一次查到的值（沒有舊值就回傳 None，
# 由呼叫端退回瀏覽器本機快取／預設深色），不讓外觀這種小事拖慢或擋住整個頁面。

CACHE_TTL_SECONDS = 3
REQUEST_TIMEOUT_SECONDS = 2.0
_MAX_CACHED_USERS = 2048
VALID_THEMES = ("light", "dark")

_cache: dict[str, tuple[float, str | None]] = {}


async def fetch_user_theme(
    iam_internal_url: str, client_id: str, client_secret: str, user_id: str, use_cache: bool = True
) -> str | None:
    """回傳 "light"／"dark"；帳號還沒選過偏好（central-iam 回 theme: null）、查不到、
    或 central-iam 暫時連不上又沒有舊快取時回傳 None——None 代表「不確定」，呼叫端
    不該把它當成深色偏好硬套。

    use_cache=False 會略過快取直接問 central-iam（結果仍會更新快取）：前端輪詢
    （/session-check）要的是「現在的偏好」，不能被剛剛才快取下來的舊值蓋住。"""
    if not user_id:
        return None
    now = time.monotonic()
    cached = _cache.get(user_id)
    if use_cache and cached and now - cached[0] < CACHE_TTL_SECONDS:
        return cached[1]
    value = cached[1] if cached else None
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{iam_internal_url}/api/client-user-theme",
                data={"client_id": client_id, "client_secret": client_secret, "user_id": user_id},
            )
            response.raise_for_status()
            theme = response.json().get("theme")
            value = theme if theme in VALID_THEMES else None
    except Exception:
        pass
    if len(_cache) >= _MAX_CACHED_USERS:
        _cache.clear()
    _cache[user_id] = (now, value)
    return value
