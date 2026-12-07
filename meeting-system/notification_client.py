import os
import time

import requests


# 跟 queue_client.py 共用 meeting-system 原本就用於 OAuth 的 client 憑證；
# 不另外引入一把「通知共用密鑰」，中央端才能把來源固定記成已驗證的
# meeting-system。通知送出失敗不能讓整場分析被判定失敗，因此採有限重試後
# 回傳 False，由主流程留下 debug log 即可。
IAM_INTERNAL_URL = os.getenv(
    "IAM_INTERNAL_URL",
    os.getenv("IAM_PUBLIC_URL", "http://127.0.0.1:8000"),
).rstrip("/")
NOTIFICATION_CLIENT_ID = os.getenv("IAM_CLIENT_ID", "meeting-system")
NOTIFICATION_CLIENT_SECRET = os.getenv("IAM_CLIENT_SECRET", "meeting-client-dev-secret")
NOTIFICATION_TIMEOUT_SECONDS = 3
NOTIFICATION_ATTEMPTS = 3


def send_meeting_status_notification(
    username: str,
    run_id: str,
    stage: str,
    meeting_title: str,
) -> bool:
    """把既有的會議完成狀態同步到中央通知中心。

    external_ref 只跟 run_id 綁定，central-iam 有唯一 constraint；同一個狀態
    因網路重試送出多次仍只會留一筆。完成結果導向永久歷史頁，失敗／取消則
    回到會議首頁查看目前狀態。
    """
    username = str(username or "").strip().lower()
    run_id = str(run_id or "").strip()
    meeting_title = str(meeting_title or "").strip() or "未命名會議"
    if not username or not run_id:
        return False

    if stage == "8/8 完成":
        title = "會議分析完成"
        message = f"「{meeting_title}」已完成分析，點擊可查看會議記錄與下載結果。"
        target_path = f"/meeting/user/history/{run_id}"
        category = "meeting_analysis"
    elif stage == "錯誤":
        title = "會議分析未完成"
        message = f"「{meeting_title}」處理時發生錯誤，請返回會議系統查看說明。"
        target_path = "/meeting/user/"
        category = "meeting_analysis_error"
    elif stage == "已取消":
        title = "會議分析已取消"
        message = f"「{meeting_title}」的分析工作已取消。"
        target_path = "/meeting/user/"
        category = "meeting_analysis_cancelled"
    else:
        return False

    payload = {
        "client_id": NOTIFICATION_CLIENT_ID,
        "client_secret": NOTIFICATION_CLIENT_SECRET,
        "username": username,
        "external_ref": f"meeting-analysis:{run_id}",
        "category": category,
        "title": title,
        "message": message,
        "target_path": target_path,
        "action_type": "none",
    }
    for attempt in range(NOTIFICATION_ATTEMPTS):
        try:
            response = requests.post(
                f"{IAM_INTERNAL_URL}/internal/notifications",
                json=payload,
                timeout=NOTIFICATION_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            return True
        except requests.RequestException:
            if attempt + 1 < NOTIFICATION_ATTEMPTS:
                time.sleep(0.5 * (attempt + 1))
    return False
