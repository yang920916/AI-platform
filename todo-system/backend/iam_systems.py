"""中央 IAM 的系統清單（POST /api/client-systems）：系統控管板靠它替每個系統建立一張主卡。

只取代號、顯示名稱、標籤與維護模式（沒有網址、密鑰或人員資料）。連不上或回傳不完整時丟 ApiError（503），
由 system_store 記成「這次沒更新」並保留最後成功的清單；絕不把連線失敗當成「系統都不見了」。
"""

import httpx

from .config import config
from .errors import ApiError

IAM_CLIENT_ID = "central-iam"
_MAX_SYSTEMS = 500


def fetch_systems(timeout: float = 10) -> list[dict]:
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-systems",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            timeout=timeout,
        )
    except httpx.HTTPError:
        raise ApiError("暫時無法連線到中央 IAM，沒有更新系統清單", 503) from None
    if response.status_code == 404:
        raise ApiError("中央 IAM 還不支援系統清單（需要重建 central-iam 容器），沒有更新系統清單", 503)
    if response.status_code == 403:
        raise ApiError("中央 IAM 不允許管理部 TODO 讀取系統清單，沒有更新系統清單", 503)
    if response.status_code != 200:
        raise ApiError(f"中央 IAM 回傳錯誤（HTTP {response.status_code}），沒有更新系統清單", 503)
    try:
        raw = response.json().get("systems")
    except (ValueError, AttributeError):
        raw = None
    if not isinstance(raw, list) or len(raw) > _MAX_SYSTEMS:
        raise ApiError("中央 IAM 回傳的系統清單格式不正確，沒有更新系統清單", 503)
    systems = []
    for item in raw:
        client_id = str(item.get("client_id", "")).strip() if isinstance(item, dict) else ""
        if not client_id or len(client_id) > 100:
            continue
        tags = [str(tag).strip()[:30] for tag in item.get("tags", []) if str(tag).strip()][:10] if isinstance(item.get("tags"), list) else []
        name = str(item.get("name") or item.get("registered_name") or client_id).strip()[:200] or client_id
        systems.append(
            {
                "clientId": client_id,
                "name": name,
                "registeredName": str(item.get("registered_name") or "").strip()[:200],
                "tags": tags,
                "maintenance": bool(item.get("maintenance_mode")),
            }
        )
    # 完整性檢查：清單一定包含中央 IAM 自己。少了它就是不完整的回應（或對錯了服務），不能拿來封存任何系統。
    if not any(item["clientId"] == IAM_CLIENT_ID for item in systems):
        raise ApiError("中央 IAM 回傳的系統清單不完整（缺少中央 IAM 自己），沒有更新系統清單", 503)
    return systems
