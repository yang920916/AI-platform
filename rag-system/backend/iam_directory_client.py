"""Thin client for central-iam's existing POST /api/client-users
(central-iam/routes/client_directory.py) -- CRM already uses this
exact endpoint to sync its own people directory, so this is not a new
central-iam API, just a new caller. One call covers both UI needs for the
permission-management modal: the department multi-select choices (derived
from the returned users' department field) and the view/edit-grant user
picker (sub + display name + department).

No retry/caching logic, matching write_proxy_client.py's same "thin
integration client" convention -- this is only called from admin-only,
low-frequency permission-management actions, not a per-request hot path."""

import httpx

from .config import config


class IamDirectoryError(RuntimeError):
    pass


def list_client_users() -> list[dict]:
    """Every account holding any role for rag-system's own OAuth client
    (sub/preferred_username/name/department/roles per client_directory.py's
    response shape). Uses rag-system's existing OAuth client credentials
    (Phase 2b Slice 1) -- no new central-iam registration needed."""
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-users",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            timeout=10,
        )
    except httpx.HTTPError as exc:
        raise IamDirectoryError(f"無法連線到中央 IAM：{exc}") from None
    if response.status_code != 200:
        raise IamDirectoryError(f"中央 IAM 回傳錯誤（HTTP {response.status_code}）")
    return response.json().get("users", [])


def list_departments() -> list[dict]:
    """central-iam 的組織樹（POST /api/departments）：深度優先的攤平清單，
    每筆含 name／parent／depth／path／user_count。授權挑選器需要這支而不是
    從使用者名單推導——上層部門（研發部…）通常沒有任何人直接掛在底下，
    從使用者身上推導不出來。舊版 central-iam 沒有這支時拋 IamDirectoryError，
    呼叫端退回從使用者名單推導（沒有層級）。"""
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/departments",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            timeout=10,
        )
    except httpx.HTTPError as exc:
        raise IamDirectoryError(f"無法連線到中央 IAM：{exc}") from None
    if response.status_code != 200:
        raise IamDirectoryError(f"中央 IAM 回傳錯誤（HTTP {response.status_code}）")
    return response.json().get("departments", [])


def find_user(subject_id: str) -> dict | None:
    return next((user for user in list_client_users() if user.get("sub") == subject_id), None)
