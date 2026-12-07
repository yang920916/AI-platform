"""中央 IAM 的帳號目錄（POST /api/client-users）：列出「在 MK_Dashboard 有任何角色」的公司帳號。

只用在主管新增人員時挑選帳號這種低頻、非核心的操作。中央 IAM 連不上時只是挑不到，
不影響專案與任務的任何功能（NEW_SUBSYSTEM_GUIDE.md §5：跨系統呼叫不能擋核心功能）。
"""

import httpx

from .config import config
from .errors import ApiError


def list_iam_users() -> list[dict]:
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-users",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            timeout=10,
        )
    except httpx.HTTPError:
        raise ApiError("暫時無法連線到中央 IAM，無法取得公司帳號清單", 503) from None
    if response.status_code != 200:
        raise ApiError(f"中央 IAM 回傳錯誤（HTTP {response.status_code}），無法取得公司帳號清單", 503)
    users = []
    for user in response.json().get("users", []):
        if not user.get("active", True):
            continue
        users.append(
            {
                "username": str(user.get("preferred_username", "")).lower(),
                "name": user.get("name") or user.get("legal_name") or "",
                "department": user.get("department") or "",
                "roles": user.get("roles", []),
            }
        )
    return users
