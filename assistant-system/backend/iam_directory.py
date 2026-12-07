"""中央 IAM 的「系統與角色」清單（V4-S3 按鈕目錄用）：按鈕要去哪個系統、誰看得到，從清單挑，不用手打。

用助理自己的 client 憑證問 POST /api/system-directory（跟 departments.py 問部門樹同一個門檻），每 5 分鐘最多問一次。
問不到（IAM 沒設定、連不上、舊版沒有這支）就回 None，管理頁的欄位退回自己輸入，其他功能照常。回傳裡沒有主機名稱：
網址用 {host}，由員工瀏覽器目前連的主機名稱代入（跟按鈕原本的規則一樣）。"""

import time

import httpx

from . import auth_routes
from .config import config

TTL_SECONDS = 300
_cache: dict = {"at": 0.0, "value": None}


def reset_cache() -> None:
    _cache.update(at=0.0, value=None)


def _clean(rows) -> list[dict]:
    systems = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("client_id"), str) or not isinstance(row.get("name"), str):
            continue
        port, path = str(row.get("port") or ""), str(row.get("path") or "/")
        roles = [
            {"role": item["role"], "label": str(item.get("label") or "")}
            for item in (row.get("roles") if isinstance(row.get("roles"), list) else [])
            if isinstance(item, dict) and isinstance(item.get("role"), str) and item["role"]
        ]
        systems.append({
            "id": row["client_id"], "name": row["name"], "roles": roles,
            "url": f"http://{{host}}:{port}{path}" if port.isdigit() and path.startswith("/") else "",
        })
    return systems


async def systems() -> list[dict] | None:
    if _cache["value"] is not None and time.monotonic() - _cache["at"] < TTL_SECONDS:
        return _cache["value"]
    if not config.oauth_client_secret:
        return None
    try:
        async with httpx.AsyncClient(timeout=2.0, transport=auth_routes.TRANSPORT) as client:
            response = await client.post(
                f"{config.iam_internal_url}/api/system-directory",
                data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            )
            response.raise_for_status()
        value = _clean(response.json().get("systems"))
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    _cache.update(at=time.monotonic(), value=value)
    return value
