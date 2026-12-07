"""代送預覽使用中央 IAM 的組織樹，送出時用部門 ID 重新確認。"""

import httpx
from uuid import UUID

from . import auth_routes
from .config import config

PATH_MAX = 2000


async def choices() -> dict[str, dict[str, str]] | None:
    """只取部門識別碼、名稱與路徑。None 表示目前無法驗證部門。"""
    if not config.oauth_client_secret:
        return None
    try:
        async with httpx.AsyncClient(timeout=2.0, transport=auth_routes.TRANSPORT) as client:
            response = await client.post(
                f"{config.iam_internal_url}/api/departments",
                data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            )
            response.raise_for_status()
        rows = response.json()["departments"]
        if not isinstance(rows, list):
            return None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None

    allowed = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            department_id = str(UUID(row.get("id", "")))
        except (ValueError, AttributeError, TypeError):
            continue
        name, path = row.get("name"), row.get("path")
        if not isinstance(name, str) or not isinstance(path, list) or not all(isinstance(part, str) for part in path):
            continue
        name = " ".join(name.replace("\x00", "").split())
        parts = [" ".join(part.replace("\x00", "").split()) for part in path]
        display_path = " › ".join(filter(None, parts)) or name
        if name and len(name) <= PATH_MAX and len(display_path) <= PATH_MAX:
            allowed[department_id] = {"id": department_id, "name": name, "path": display_path}
    return allowed
