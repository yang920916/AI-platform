"""中央 IAM 的帳號目錄（POST /api/client-users）：列出「在額度監控有任何角色」的公司帳號。

用來做兩件事：成員失去 quota:user／quota:admin 後，清除他的連結；更新總覽上顯示的成員姓名。
中央 IAM 連不上時只是這一輪不做，下一輪再試，不影響額度查看（NEW_SUBSYSTEM_GUIDE.md §5）。
"""

import httpx

from .config import config


class DirectoryUnavailable(Exception):
    """目前問不到名單（連不上、被拒絕、回應異常）。"""


def list_role_holders() -> dict[str, dict]:
    """回傳 {帳號: {"name": 顯示名稱, "roles": 持有的角色}}：目前仍啟用、且持有 quota:user 或 quota:admin 的人。"""
    if not config.oauth_client_secret:
        raise DirectoryUnavailable("沒有設定中央 IAM 憑證")
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-users",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            timeout=10,
        )
    except httpx.HTTPError:
        raise DirectoryUnavailable("暫時無法連線到中央 IAM") from None
    if response.status_code != 200:
        raise DirectoryUnavailable(f"中央 IAM 回傳 HTTP {response.status_code}")
    try:
        users = response.json()["users"]
        if not isinstance(users, list):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise DirectoryUnavailable("中央 IAM 的回應格式不符") from None
    holders: dict[str, dict] = {}
    for user in users:
        if not isinstance(user, dict) or not user.get("active", True):
            continue
        if not set(user.get("roles", [])) & set(config.allowed_roles):
            continue
        username = str(user.get("preferred_username", "")).strip().lower()
        if username:
            holders[username] = {"name": user.get("name") or user.get("legal_name") or "", "roles": [r for r in user.get("roles", []) if r in config.allowed_roles]}
    return holders
