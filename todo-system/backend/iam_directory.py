"""中央 IAM 的帳號目錄（POST /api/client-users）：列出「在管理部 TODO 有任何角色」的公司帳號，
以及他們的大頭照（POST /api/client-user-avatar）。

用在管理部替卡片挑選成員／@提及，以及畫面上顯示頭像。中央 IAM 連不上時只是挑不到人、頭像退回姓名縮寫，
看板的其他功能完全不受影響（NEW_SUBSYSTEM_GUIDE.md §5：跨系統呼叫不能擋核心功能）。
結果在記憶體快取一分鐘；組畫面資料用的 known_users() 絕不丟錯、最多等 3 秒，失敗後 30 秒內不再重試。
"""

import threading
import time

import httpx

from .config import config
from .errors import ApiError

_CACHE_SECONDS = 60
_FAIL_COOLDOWN_SECONDS = 30
_AVATAR_CACHE_MAX = 300
_AVATAR_TYPES = {"image/jpeg", "image/png", "image/webp"}
_AVATAR_MAX_BYTES = 3 * 1024 * 1024
_cache: dict = {"at": 0.0, "failed_at": -1e9, "users": [], "subs": {}}
_avatar_cache: dict = {}
_lock = threading.Lock()
_refreshing = False  # 背景更新人員清單進行中（known_users(wait=False)）
_generation = 0  # clear_cache 一次加一；背景更新只在世代沒變時才寫回


def _fetch(timeout: float = 10) -> tuple[list[dict], dict[str, str]]:
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-users",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            timeout=timeout,
        )
    except httpx.HTTPError:
        raise ApiError("暫時無法連線到中央 IAM，無法取得人員清單", 503) from None
    if response.status_code != 200:
        raise ApiError(f"中央 IAM 回傳錯誤（HTTP {response.status_code}），無法取得人員清單", 503)
    users = []
    subs: dict[str, str] = {}
    for user in response.json().get("users", []):
        if not user.get("active", True):
            continue
        username = str(user.get("preferred_username", "")).strip().lower()
        if not username:
            continue
        roles = user.get("roles", [])
        avatar = user.get("avatar_version")
        users.append(
            {
                "username": username,
                "name": user.get("name") or user.get("legal_name") or username,
                "department": user.get("department") or "",
                "isAdmin": config.admin_role in roles,
                # 大頭照的版本（更換照片就會變）；沒有大頭照是 None。
                "avatar": str(avatar) if avatar else None,
            }
        )
        subs[username] = str(user.get("sub", ""))
    # 管理部（TODO:admin）排前面，再依姓名。
    users.sort(key=lambda item: (not item["isAdmin"], item["name"], item["username"]))
    return users, subs


def _load(timeout: float) -> list[dict]:
    users, subs = _fetch(timeout)
    with _lock:
        _cache.update(at=time.monotonic(), users=users, subs=subs)
    return list(users)


def list_directory(force: bool = False) -> list[dict]:
    with _lock:
        if not force and _cache["users"] and time.monotonic() - _cache["at"] < _CACHE_SECONDS:
            return list(_cache["users"])
    return _load(10)


def _refresh_in_background() -> None:
    """在背景更新人員清單（同時只有一個）；失敗就記下時間，30 秒內不再試。呼叫的人不等它。
    clear_cache() 之後才完成的舊結果不寫回（_generation 不同），測試與換設定時不會被舊資料污染。"""
    global _refreshing
    with _lock:
        if _refreshing:
            return
        _refreshing = True
        generation = _generation

    def run() -> None:
        global _refreshing
        try:
            users, subs = _fetch(3)
        except ApiError:
            with _lock:
                if generation == _generation:
                    _cache["failed_at"] = time.monotonic()
        except Exception:  # 背景工作不能讓例外跑出去；下一次請求會再試
            pass
        else:
            with _lock:
                if generation == _generation:
                    _cache.update(at=time.monotonic(), users=users, subs=subs)
        finally:
            with _lock:
                if generation == _generation:
                    _refreshing = False

    threading.Thread(target=run, name="iam-users-refresh", daemon=True).start()


def known_users(wait: bool = True) -> list[dict]:
    """盡力而為的人員清單：絕不丟錯。一分鐘內用快取；快取過期但有舊的清單時，直接用舊的、背景更新（每個頁面打開都會用到，
    不能因為中央 IAM 慢就讓頁面等）。完全沒有快取（第一次）：wait=True 最多等 3 秒，連不上就回空的、30 秒內不再重試；
    wait=False（系統板）連第一次也不等——回空清單（姓名先用帳號、沒有大頭照），背景取得後下一次請求就有了。"""
    with _lock:
        now = time.monotonic()
        if _cache["users"] and now - _cache["at"] < _CACHE_SECONDS:
            return list(_cache["users"])
        if now - _cache["failed_at"] < _FAIL_COOLDOWN_SECONDS:
            return list(_cache["users"])
        stale = bool(_cache["users"])
    if stale or not wait:
        _refresh_in_background()
        with _lock:
            return list(_cache["users"])
    try:
        return _load(3)
    except ApiError:
        with _lock:
            _cache["failed_at"] = time.monotonic()
            return list(_cache["users"])


def avatar_versions(usernames, wait: bool = True) -> dict[str, str]:
    """{帳號: 大頭照版本}，只含 usernames 裡有大頭照的人（畫面資料只帶「這個畫面用得到」的人）。wait=False 的意思見 known_users。"""
    wanted = {str(name).strip().lower() for name in usernames if name}
    if not wanted:
        return {}
    return {user["username"]: user["avatar"] for user in known_users(wait) if user["username"] in wanted and user["avatar"]}


def avatar_image(username: str) -> tuple[bytes, str] | None:
    """向中央 IAM 取某人的大頭照內容（(位元組, 類型)）；沒有或取不到回 None。同一個版本只取一次（記憶體快取）。"""
    username = username.strip().lower()
    user = next((item for item in known_users() if item["username"] == username), None)
    if not user or not user["avatar"]:
        return None
    with _lock:
        sub = _cache["subs"].get(username, "")
        cached = _avatar_cache.get((username, user["avatar"]))
    if cached:
        return cached
    if not sub:
        return None
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-user-avatar",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret, "user_id": sub},
            timeout=5,
        )
    except httpx.HTTPError:
        return None
    media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if response.status_code != 200 or media_type not in _AVATAR_TYPES or not response.content or len(response.content) > _AVATAR_MAX_BYTES:
        return None
    result = (response.content, media_type)
    with _lock:
        for key in [key for key in _avatar_cache if key[0] == username]:
            del _avatar_cache[key]  # 同一個人只留最新版本
        if len(_avatar_cache) >= _AVATAR_CACHE_MAX:
            _avatar_cache.pop(next(iter(_avatar_cache)))
        _avatar_cache[(username, user["avatar"])] = result
    return result


def clear_cache() -> None:
    global _generation, _refreshing
    with _lock:
        _generation += 1
        _refreshing = False
        _cache.update(at=0.0, failed_at=-1e9, users=[], subs={})
        _avatar_cache.clear()
