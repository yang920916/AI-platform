import time

import httpx

from backend.config import config

# EduTrack 沒有自己的維護模式開關，旗標統一由 central-iam 保管（見
# central-iam/routes/admin_ops.py 的 /admin/maintenance、
# central-iam/routes/misc_api.py 的 /api/maintenance-status/{client_id}）。
# 比照 meeting-system/maintenance.py 的做法：短時間快取查詢結果，避免
# 每個請求都同步呼叫 central-iam；central-iam 短暫連不上時沿用上一次
# 查到的結果（預設 False，不擋人），不讓它的短暫故障連帶把 EduTrack
# 對一般使用者也關掉。

CACHE_TTL_SECONDS = 10

_cache = {"value": False, "checked_at": 0.0}


async def is_maintenance_mode() -> bool:
    now = time.monotonic()
    if now - _cache["checked_at"] < CACHE_TTL_SECONDS:
        return _cache["value"]
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(
                f"{config.iam_internal_url}/api/maintenance-status/edutrack"
            )
            response.raise_for_status()
            _cache["value"] = bool(response.json().get("maintenance_mode", False))
    except Exception:
        pass
    _cache["checked_at"] = now
    return _cache["value"]


MAINTENANCE_HTML = """
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>系統維護中｜教育訓練時數管理系統</title>
<style>
*{box-sizing:border-box} body{font-family:Inter,system-ui,-apple-system,sans-serif;background:#12163f;background-image:radial-gradient(circle at 15% 12%,rgba(235,103,14,.16) 0%,transparent 45%),radial-gradient(circle at 85% 88%,rgba(255,255,255,.05) 0%,transparent 50%);background-attachment:fixed;color:#ffffff;margin:0;min-height:100vh}
main{position:relative;z-index:1;max-width:480px;margin:14vh auto;background:rgba(42,53,130,.4);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);padding:40px;border:1px solid rgba(255,255,255,.14);border-radius:24px;box-shadow:0 24px 70px rgba(0,0,0,.5);text-align:center}
.icon{font-size:40px;margin-bottom:8px}
h1{color:#ffffff;margin:0 0 14px;font-size:26px}
p{color:#9fa4d1;line-height:1.7;margin:0 0 28px}
.button{display:block;width:100%;padding:14px;border:0;border-radius:12px;background:rgba(255,255,255,.04);color:#eb670e;border:1px solid rgba(235,103,14,.4);font-size:16px;font-weight:750;text-align:center;text-decoration:none;cursor:pointer}
</style></head><body><main>
<div class="icon">🛠️</div>
<h1>系統維護中</h1>
<p>教育訓練時數管理系統目前正在進行維護，暫時無法使用，請稍後再試。</p>
<a class="button" href="/portal">🏠 返回AI 工具間</a>
</main></body></html>
"""
