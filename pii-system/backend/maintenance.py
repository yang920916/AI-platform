import time

import httpx

# pii-system 沒有權限讀 central-iam 的 iam schema（服務間資料庫權限
# 刻意隔離，見 database/bootstrap/service_roles.sql），維護模式的旗標只能
# 用 HTTP 問 central-iam。這裡用短時間快取查詢結果，避免每個請求都同步
# 呼叫 central-iam：平常 CACHE_TTL_SECONDS 內都直接回傳快取值，
# central-iam 短暫連不上時則沿用上一次查到的結果（預設為 False，不擋
# 人），避免它的短暫故障就把整個去識別化系統對一般使用者關掉。

CACHE_TTL_SECONDS = 10

_cache = {"value": False, "checked_at": 0.0}


async def is_maintenance_mode(iam_internal_url: str, client_id: str) -> bool:
    now = time.monotonic()
    if now - _cache["checked_at"] < CACHE_TTL_SECONDS:
        return _cache["value"]
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(f"{iam_internal_url}/api/maintenance-status/{client_id}")
            response.raise_for_status()
            _cache["value"] = bool(response.json().get("maintenance_mode", False))
    except Exception:
        pass
    _cache["checked_at"] = now
    return _cache["value"]
