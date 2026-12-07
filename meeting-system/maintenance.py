import time

import httpx

from public_theme import public_page
from web_layout import icon_svg

# meeting-system 沒有自己的資料庫，維護模式的旗標由 central-iam 統一保管
# （見 central-iam/app.py 的 /admin/maintenance、/api/maintenance-status）。
# 這裡用短時間快取查詢結果，避免每個請求都同步呼叫 central-iam：平常
# CACHE_TTL_SECONDS 內都直接回傳快取值，central-iam 短暫連不上時則沿用
# 上一次查到的結果（預設為 False，不擋人），避免它的短暫故障就把整個
# 會議系統對一般使用者關掉。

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


# 相對路徑 /home（gateway.py 的 central_home()）會依當下請求的主機名稱轉去
# 中央 IAM 的 /portal，這裡不需要、也拿不到 request 物件組完整網址。
MAINTENANCE_HTML = public_page(
    title="系統維護中",
    heading="系統維護中",
    icon=icon_svg("tool", size=48),
    body_html="<p>會議系統目前正在進行維護，暫時無法使用，請稍後再試。</p>",
    actions_html=f'<div class="actions"><a class="button secondary" href="/home">{icon_svg("home", size=18)} 返回主頁</a></div>',
)
