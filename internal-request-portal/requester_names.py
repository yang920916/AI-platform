"""Resolve requesters' legal names from central IAM.

``submissions.requester`` is a snapshot taken at submit time, so older rows
hold the nickname the user had then.  Reads look the legal name up again by
``requester_username`` through IAM's ``POST /api/client-users`` (the same
server-to-server call the notification client uses) and fall back to the stored
snapshot whenever IAM cannot answer, so listing requests never depends on IAM.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


logger = logging.getLogger(__name__)

IAM_INTERNAL_URL = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
CLIENT_ID = os.getenv("REQUEST_PORTAL_CLIENT_ID", "internal-request-portal")
CLIENT_SECRET = os.getenv("REQUEST_PORTAL_CLIENT_SECRET", "")
TIMEOUT_SECONDS = 3
CACHE_SECONDS = 300
RETRY_SECONDS = 30

_lock = threading.Lock()
_names: dict[str, str] = {}
_next_refresh = 0.0


def _key(username: str) -> str:
    return str(username or "").strip().upper()


def _fetch() -> dict[str, str]:
    body = urllib.parse.urlencode({"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}).encode()
    request = urllib.request.Request(
        f"{IAM_INTERNAL_URL}/api/client-users",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        users = json.loads(response.read()).get("users", [])
    return {
        _key(user.get("preferred_username")): str(user.get("legal_name") or "").strip()
        for user in users
        if _key(user.get("preferred_username")) and str(user.get("legal_name") or "").strip()
    }


def legal_names() -> dict[str, str]:
    """Upper-cased username -> legal name; the last known map if IAM is down."""
    global _names, _next_refresh
    with _lock:
        if time.monotonic() < _next_refresh:
            return _names
        if not CLIENT_SECRET:
            _next_refresh = time.monotonic() + RETRY_SECONDS
            return _names
        try:
            _names = _fetch()
            _next_refresh = time.monotonic() + CACHE_SECONDS
        except (urllib.error.URLError, TimeoutError, ValueError):
            logger.warning("無法向中央 IAM 取得本名，提出人暫用送出當時的名稱")
            _next_refresh = time.monotonic() + RETRY_SECONDS
        return _names


def apply(item: dict) -> dict:
    """Replace ``item['requester']`` with the account's current legal name."""
    name = legal_names().get(_key(item.get("requester_username")))
    if name:
        item["requester"] = name
    return item


def legal_name(username: str) -> str:
    """The account's current legal name, or "" when IAM does not know it."""
    return legal_names().get(_key(username), "")


def usernames_matching(text: str) -> list[str]:
    """Accounts whose legal name contains ``text`` (for searching by 本名)."""
    needle = text.casefold()
    return [username for username, name in legal_names().items() if needle in name.casefold()]


# ── 公司人員名單（付費 AI 工具的授權人員挑選、管理部名單）──────────────────
# 和本名分開快取：本名只要對照表，這裡要完整的帳號資料（部門、是否停用、角色）。

_people_lock = threading.Lock()
_people: list[dict] | None = None
_people_next_refresh = 0.0


def _fetch_people() -> list[dict]:
    body = urllib.parse.urlencode({"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}).encode()
    request = urllib.request.Request(
        f"{IAM_INTERNAL_URL}/api/client-users",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        users = json.loads(response.read()).get("users", [])
    people = []
    for user in users:
        username = str(user.get("preferred_username") or "").strip()
        if not username:
            continue
        people.append({
            "username": username,
            "name": str(user.get("legal_name") or user.get("name") or username).strip(),
            "department": str(user.get("department") or "").strip(),
            "active": bool(user.get("active")),
            "roles": [str(role) for role in (user.get("roles") or [])],
        })
    return people


def directory() -> list[dict] | None:
    """中央 IAM 上在需求提報系統有角色的帳號（含停用的）；IAM 從來沒回應過時是 None。

    IAM 暫時連不上時沿用上一次的名單；呼叫端遇到 None 要明確告訴使用者「稍後再試」，不能當成沒有人。
    """
    global _people, _people_next_refresh
    with _people_lock:
        if time.monotonic() < _people_next_refresh:
            return _people
        if not CLIENT_SECRET:
            _people_next_refresh = time.monotonic() + RETRY_SECONDS
            return _people
        try:
            _people = _fetch_people()
            _people_next_refresh = time.monotonic() + CACHE_SECONDS
        except (urllib.error.URLError, TimeoutError, ValueError):
            logger.warning("無法向中央 IAM 取得人員名單，沿用上一次的名單")
            _people_next_refresh = time.monotonic() + RETRY_SECONDS
        return _people


def admin_usernames() -> list[str] | None:
    """需求提報管理部（request:admin、帳號未停用）的帳號，小寫；名單取不到時是 None。"""
    people = directory()
    if people is None:
        return None
    return sorted({p["username"].lower() for p in people if p["active"] and "request:admin" in p["roles"]})
