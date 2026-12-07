"""把通知送進中央 IAM 的通知中心（POST /internal/notifications）。

用 MK_Dashboard 自己的 OAuth client 憑證驗證；external_ref 在同一來源內唯一，所以網路逾時後
重送只會更新同一則通知，不會讓使用者看到重複的提醒。中央 IAM 連不上時只是這一則送不出去
（會重試），不影響專案與任務的任何操作（NEW_SUBSYSTEM_GUIDE.md §5）。
"""

from dataclasses import dataclass

import httpx

from ..config import config

CATEGORY = "mk-reminder"


@dataclass(frozen=True)
class SendResult:
    ok: bool
    retry: bool = False
    error: str = ""


def configured() -> bool:
    return bool(config.oauth_client_secret)


def send(username: str, external_ref: str, title: str, message: str, target_path: str) -> SendResult:
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/internal/notifications",
            json={
                "client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret,
                "external_ref": external_ref, "category": CATEGORY, "title": title, "message": message,
                "target_path": target_path, "action_type": "none", "username": username,
            },
            timeout=8,
        )
    except httpx.HTTPError:
        return SendResult(False, True, "暫時無法連線到中央 IAM")
    if response.status_code == 200:
        return SendResult(True)
    if response.status_code == 404:
        return SendResult(False, False, "中央 IAM 找不到這位收件人（帳號不存在或已停用）")
    if response.status_code == 401:
        return SendResult(False, False, "中央 IAM 拒絕了 MK_Dashboard 的憑證，請檢查 MK_DASHBOARD_IAM_CLIENT_SECRET")
    if response.status_code < 500 and response.status_code != 429:
        return SendResult(False, False, f"中央 IAM 拒絕了這則通知（HTTP {response.status_code}）")
    return SendResult(False, True, f"中央 IAM 暫時無法處理（HTTP {response.status_code}）")
