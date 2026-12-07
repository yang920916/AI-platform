"""使用者在中央平台選的深色／淺色偏好（存在 central-iam 的帳號上，跨裝置同步）。

跟會議系統一樣用伺服器對伺服器的 /api/client-user-theme（本系統自己的 client 憑證）查，
頁面載入時帶給前端，使用者不用在這裡重選一次。外觀是錦上添花：結果快取一分鐘，
中央平台連不上或沒回答時回傳 None，前端退回瀏覽器本機設定／系統預設，絕不拖慢或擋住看板。
"""

import threading
import time

import httpx

from .config import config

CACHE_SECONDS = 60
TIMEOUT_SECONDS = 2.0
VALID_THEMES = ("light", "dark")
_MAX_CACHED = 2048

_cache: dict[str, tuple[float, str | None]] = {}
_lock = threading.Lock()
_refreshing: set[str] = set()  # 正在背景更新的人（user_theme）
_generation = 0  # clear_cache 一次加一；背景更新只在世代沒變時才寫回


def _ask(user_id: str, fallback: str | None) -> str | None:
    """向中央平台問這個人選的主題；問不到（連不上、逾時、回應怪怪的）就回 fallback。"""
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-user-theme",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret, "user_id": user_id},
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        theme = response.json().get("theme")
        return theme if theme in VALID_THEMES else None
    except Exception:
        return fallback


def _remember(user_id: str, moment: float, value: str | None) -> None:
    with _lock:
        if len(_cache) >= _MAX_CACHED:
            _cache.clear()
        _cache[user_id] = (moment, value)


def _refresh_in_background(user_id: str, previous: str | None) -> None:
    """過期的答案先用著，背景去問；同一個人同時只問一次。失敗就沿用舊答案、一分鐘後再試。
    clear_cache() 之後才回來的舊結果不寫回（_generation 不同）。"""
    with _lock:
        if user_id in _refreshing:
            return
        _refreshing.add(user_id)
        generation = _generation

    def run() -> None:
        try:
            value = _ask(user_id, previous)
            with _lock:
                current = generation == _generation
            if current:
                _remember(user_id, time.monotonic(), value)
        finally:
            with _lock:
                if generation == _generation:
                    _refreshing.discard(user_id)

    threading.Thread(target=run, name="theme-refresh", daemon=True).start()


def user_theme(user_id: str) -> str | None:
    """這個人在中央平台選的主題（light／dark），沒選或查不到是 None。一分鐘內用快取；快取過期但有舊答案時，
    直接用舊答案、背景更新——每個頁面打開都要問它，不能因為中央平台慢就讓頁面等。完全沒有快取（第一次）才等，最多 2 秒。"""
    if not user_id or not config.oauth_client_secret:
        return None
    now = time.monotonic()
    with _lock:
        cached = _cache.get(user_id)
        if cached and now - cached[0] < CACHE_SECONDS:
            return cached[1]
    if cached:
        _refresh_in_background(user_id, cached[1])
        return cached[1]
    value = _ask(user_id, None)
    _remember(user_id, now, value)
    return value


def clear_cache() -> None:
    global _generation
    with _lock:
        _generation += 1
        _refreshing.clear()
        _cache.clear()
