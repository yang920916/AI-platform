"""向中央 IAM 領「案件序號」排隊（比照會議系統的 queue_client）：一次產生月報草稿是一個案件，
這個案件的每一次 Gateway 呼叫都帶同一個 priority，所以與會議分析等其他系統共用同一套排隊、不會互相擠壓。

身分用本系統與中央 IAM 註冊時的 client_id／client_secret（TODO_IAM_CLIENT_SECRET），不是自報的欄位。
全部是「盡力而為」：中央 IAM 連不上、逾時、回錯誤，一律當成沒領到（priority 為 None），草稿照常產生。
"""

import httpx

from .config import config

TIMEOUT_SECONDS = 3


def _post(path: str, body: dict) -> dict | None:
    if not (config.queue_enabled and config.oauth_client_secret):
        return None
    try:
        response = httpx.post(
            f"{config.iam_internal_url}{path}",
            json={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret, **body},
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        return None


def register_case(external_ref: str, username: str = "") -> tuple[int | None, str | None]:
    """領今天的序號當 priority。回傳 (priority, case_id)，領不到是 (None, None)。"""
    data = _post("/internal/queue/register-case", {"external_ref": external_ref, **({"username": username} if username else {})})
    if not data:
        return None, None
    return data.get("priority"), data.get("case_id")


def mark_case_status(case_id: str | None, status: str) -> None:
    """回報案件狀態（running／completed／cancelled），給排隊儀表板顯示用；失敗就算了。"""
    if case_id:
        _post(f"/internal/queue/cases/{case_id}/status", {"status": status})


def report_task_id(case_id: str | None, task_id: str | None) -> None:
    """把一次 Gateway 呼叫的工作編號回報給中央 IAM；抓不到或回報失敗都不影響草稿。"""
    if case_id and task_id:
        _post(f"/internal/queue/cases/{case_id}/tasks", {"task_id": task_id})
