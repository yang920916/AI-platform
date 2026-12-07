from typing import Optional, Tuple

import httpx
import requests

from backend.config import config


async def register_case(job_id: str, username: str = "") -> Tuple[Optional[int], Optional[str]]:
    """開始處理一次去識別化請求時呼叫一次，跟 central-iam 領一個今天的
    序號當 priority，這個案件（含後續多輪 chat-tune）呼叫 Gateway 時都帶著
    同一個 priority。central-iam 逾時、或任何錯誤一律回傳 (None, None)——
    案件註冊失敗不能擋住去識別化處理，只是這次請求的 Gateway 呼叫會退回
    不帶 priority（等同 Gateway 對未帶 priority 請求的預設行為）。重複呼叫
    同一個 job_id（例如重試）central-iam 端會回傳同一筆既有登記，不會
    重複計數。

    username 選填、會存進 central-iam 的 queue.cases.owner_username，給
    即時排隊儀表板（/portal）顯示「誰的案件」與插隊功能辨識案件擁有者
    用；回傳的 case_id 要存進 SESSION_CACHE，之後回報案件狀態
    （mark_case_status）要用到。

    身分驗證沿用這個系統原本就有、跟 central-iam 做 OAuth 交換 Token 用的
    client_id／client_secret（config.oauth_client_id／oauth_client_secret），
    不是另外發一把共用密鑰——見 central-iam/app.py 的 register_queue_case
    說明：case 的身分是密鑰驗證過的 client_id，不是自報欄位。"""
    try:
        payload = {
            "client_id": config.oauth_client_id,
            "client_secret": config.oauth_client_secret,
            "external_ref": job_id,
        }
        if username:
            payload["username"] = username
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.post(
                f"{config.iam_internal_url}/internal/queue/register-case",
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
            return data.get("priority"), data.get("case_id")
    except Exception:
        return None, None


async def mark_case_status(case_id: Optional[str], status: str) -> None:
    """回報這個案件目前的生命週期狀態（running/completed），讓
    /api/queue/live 即時儀表板知道要不要繼續把這個案件列在排隊中。案件
    沒有註冊成功（case_id 是 None）或任何錯誤都靜靜跳過，不影響去識別化
    處理本身——這只是給儀表板顯示用的附加資訊。"""
    if not case_id:
        return
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            await client.post(
                f"{config.iam_internal_url}/internal/queue/cases/{case_id}/status",
                json={
                    "client_id": config.oauth_client_id,
                    "client_secret": config.oauth_client_secret,
                    "status": status,
                },
            )
    except Exception:
        pass


def mark_case_status_sync(case_id: Optional[str], status: str) -> None:
    """mark_case_status 的同步版本，給 /api/deidentify/chat-tune 這種沒有
    宣告成 async def（FastAPI 會放進 threadpool 執行，不是事件迴圈本身）
    的路由用——這種情況下不能直接 await httpx.AsyncClient，改用同步的
    requests，跟這個系統其他呼叫 Ollama 的地方（ollama_client.py）同一套
    作法。行為與 mark_case_status 相同：找不到 case_id、任何錯誤都靜靜
    跳過。"""
    if not case_id:
        return
    try:
        requests.post(
            f"{config.iam_internal_url}/internal/queue/cases/{case_id}/status",
            json={
                "client_id": config.oauth_client_id,
                "client_secret": config.oauth_client_secret,
                "status": status,
            },
            timeout=3.0,
        )
    except requests.RequestException:
        pass
