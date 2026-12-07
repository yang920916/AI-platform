import httpx

from backend.config import config


async def fetch_central_audit_logs(limit: int = 100) -> list[dict]:
    """向中央 IAM 要跟這個系統相關的事件（例如維護模式切換），跟本地的
    audit_logger 紀錄合併顯示，系統管理者不用另外登入中央平台也看得到
    誰對這個系統做了維護模式開關。查詢失敗時安靜地回傳空清單，不影響
    稽核紀錄頁面其他內容的顯示。"""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(
                f"{config.iam_internal_url}/api/audit-logs/{config.oauth_client_id}",
                headers={"Authorization": f"Bearer {config.oauth_client_secret}"},
                params={"limit": limit},
            )
            response.raise_for_status()
            return response.json().get("logs", [])
    except Exception:
        return []
