import os

import httpx

# 獨立讀自己的一份設定值，不去 import gateway.py 裡的常數——gateway.py
# 會 import routes_admin.py，routes_admin.py 又要用到這個模組，避免循環
# 匯入（跟 session_auth.py 開頭註解講的是同一個理由）。

IAM_INTERNAL_URL = os.getenv("IAM_INTERNAL_URL", os.getenv("IAM_PUBLIC_URL", "http://127.0.0.1:8000")).rstrip("/")
CLIENT_ID = os.getenv("IAM_CLIENT_ID", "meeting-system")
CLIENT_SECRET = os.getenv("IAM_CLIENT_SECRET", "meeting-client-dev-secret")


async def fetch_central_audit_logs(limit: int = 100) -> list[dict]:
    """向中央 IAM 要跟這個系統相關的事件（例如維護模式切換），跟本地的
    admin_audit_logger 紀錄合併顯示，系統管理者不用另外登入中央平台也
    看得到誰對這個系統做了維護模式開關。查詢失敗時安靜地回傳空清單，
    不影響稽核紀錄頁面其他內容的顯示。"""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(
                f"{IAM_INTERNAL_URL}/api/audit-logs/{CLIENT_ID}",
                headers={"Authorization": f"Bearer {CLIENT_SECRET}"},
                params={"limit": limit},
            )
            response.raise_for_status()
            return response.json().get("logs", [])
    except Exception:
        return []
