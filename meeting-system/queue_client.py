import os
from typing import Optional

import requests

# 獨立讀自己的一份設定值，不去 import gateway.py 裡的常數——理由跟
# central_audit.py 開頭註解一樣（避免循環匯入）。這裡用同步的 requests，
# 不是 central_audit.py 的 httpx.AsyncClient，因為呼叫端 process_meeting_audio
# 是跑在背景 thread 裡的同步程式碼（跟 app.py 其他呼叫 Gateway 的函式一樣），
# 不是 async 的 FastAPI route handler。

IAM_INTERNAL_URL = os.getenv("IAM_INTERNAL_URL", os.getenv("IAM_PUBLIC_URL", "http://127.0.0.1:8000")).rstrip("/")
# 沿用這個系統原本就有、跟 central-iam 做 OAuth 交換 Token 用的 client_id／
# client_secret（見 gateway.py 的 CLIENT_ID／CLIENT_SECRET），不是另外發一把
# 共用密鑰——central-iam 那端用 client_secret 驗證，換回來的案件身分就是
# 這組已經驗證過的 client_id，不是自己在 body 裡宣告「我是 meeting」就
# 算數，見 central-iam/app.py 的 register_queue_case 說明。
QUEUE_CLIENT_ID = os.getenv("IAM_CLIENT_ID", "meeting-system")
QUEUE_CLIENT_SECRET = os.getenv("IAM_CLIENT_SECRET", "meeting-client-dev-secret")
QUEUE_REGISTER_TIMEOUT_SECONDS = 3


def register_case(run_id: str, owner_username: str = "") -> tuple[Optional[int], Optional[str]]:
    """開始處理一場會議時呼叫一次，跟 central-iam 領一個今天的序號當
    priority，這場會議後續觸發的所有 Gateway（LLM/STT）呼叫都帶著同一個
    priority。central-iam 逾時、或任何錯誤一律回傳 (None, None)——案件
    註冊失敗不能擋住會議處理，只是這場會議的 Gateway 呼叫會退回不帶
    priority（等同 Gateway 對未帶 priority 請求的預設行為）。重複呼叫同一個
    run_id（例如重試）central-iam 端會回傳同一筆既有登記，不會重複計數。

    owner_username 選填、會存進 central-iam 的 queue.cases.owner_username，
    給即時排隊儀表板（/portal）顯示「誰的案件」與插隊功能辨識案件擁有者
    用；回傳的 case_id 要記在 RunPaths.queue_case_id，之後回報案件狀態
    （mark_case_status）跟 Gateway task_id（report_task_id）都要用到。"""
    try:
        payload = {
            "client_id": QUEUE_CLIENT_ID,
            "client_secret": QUEUE_CLIENT_SECRET,
            "external_ref": run_id,
        }
        if owner_username:
            payload["username"] = owner_username
        response = requests.post(
            f"{IAM_INTERNAL_URL}/internal/queue/register-case",
            json=payload,
            timeout=QUEUE_REGISTER_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
        return data.get("priority"), data.get("case_id")
    except (requests.RequestException, ValueError):
        return None, None


def mark_case_status(case_id: Optional[str], status: str) -> None:
    """回報這場會議目前的生命週期狀態（running/completed/cancelled），
    讓 /api/queue/live 即時儀表板知道要不要繼續把這個案件列在排隊中。
    案件沒有註冊成功（case_id 是 None）或任何錯誤都靜靜跳過，不影響會議
    處理本身——這只是給儀表板顯示用的附加資訊。"""
    if not case_id:
        return
    try:
        requests.post(
            f"{IAM_INTERNAL_URL}/internal/queue/cases/{case_id}/status",
            json={
                "client_id": QUEUE_CLIENT_ID,
                "client_secret": QUEUE_CLIENT_SECRET,
                "status": status,
            },
            timeout=QUEUE_REGISTER_TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        pass


def report_task_id(case_id: Optional[str], task_id: Optional[str]) -> None:
    """回報這個案件觸發的一次 Gateway 呼叫拿到的 task_id，累積進
    central-iam queue.cases.gateway_task_ids。案件沒有註冊成功、沒有
    task_id、或任何錯誤都靜靜跳過。"""
    if not case_id or not task_id:
        return
    try:
        requests.post(
            f"{IAM_INTERNAL_URL}/internal/queue/cases/{case_id}/tasks",
            json={
                "client_id": QUEUE_CLIENT_ID,
                "client_secret": QUEUE_CLIENT_SECRET,
                "task_id": task_id,
            },
            timeout=QUEUE_REGISTER_TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        pass
