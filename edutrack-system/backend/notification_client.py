"""把 EduTrack 的審核事件推送到中央 IAM 通知中心（enterprise-ai-platform 母系統首頁的鈴鐺）。

比照 meeting-system/notification_client.py：沿用 EduTrack 既有的 OAuth
client_id／client_secret 呼叫 central-iam 的 POST /internal/notifications，
中央端以驗證後的 client 當來源（見 central-iam/INTERNAL_NOTIFICATION_API.md）。

跨系統呼叫只是「加分」功能（NEW_SUBSYSTEM_GUIDE.md 第 5 節）：路由用
BackgroundTasks 在回應送出之後才執行這裡的函式，central-iam 掛掉或逾時
只會記 log，不會拖慢或擋下申報／審核本身。
"""

import logging
import time

import httpx

from backend.config import config
from backend.database import edutrack_db

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 3
ATTEMPTS = 3
ADMIN_ROLE = "edutrack:admin"
MESSAGE_MAX_LENGTH = 1200  # central-iam 對 message 的長度上限

# 通知連結只能是 EduTrack 內的相對路徑，central-iam 會接上 EduTrack 的公開網址。
REVIEW_TARGET_PATH = "/?tab=review"
HOME_TARGET_PATH = "/"


def _client_credentials() -> dict:
    return {"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret}


def _send(payload: dict) -> bool:
    """送出一則通知；external_ref 固定，逾時重送只會更新同一筆，不會重複。"""
    body = {**_client_credentials(), "action_type": "none", **payload}
    body["message"] = body["message"][:MESSAGE_MAX_LENGTH]
    for attempt in range(ATTEMPTS):
        try:
            response = httpx.post(
                f"{config.iam_internal_url}/internal/notifications",
                json=body,
                timeout=TIMEOUT_SECONDS,
            )
        except httpx.HTTPError:
            if attempt + 1 < ATTEMPTS:
                time.sleep(0.5 * (attempt + 1))
            continue
        if response.status_code == 200:
            return True
        if 400 <= response.status_code < 500:
            # 收件人不在中央 IAM、憑證錯誤等——重送也不會成功
            logger.warning(
                "central-iam 拒絕通知 %s（HTTP %s）", body["external_ref"], response.status_code
            )
            return False
        if attempt + 1 < ATTEMPTS:
            time.sleep(0.5 * (attempt + 1))
    logger.warning("通知 %s 送不到 central-iam，已放棄", body["external_ref"])
    return False


def _admin_usernames() -> set[str]:
    """edutrack:admin 以中央 IAM 為準（含還沒登入過 EduTrack 的 HR）；中央查
    不到時退回本地員工名冊的 role='hr'（每次 SSO 登入時由 IAM 角色同步）。"""
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-users",
            data=_client_credentials(),
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return {
            str(user["preferred_username"]).strip().lower()
            for user in response.json().get("users", [])
            if user.get("active") and ADMIN_ROLE in (user.get("roles") or [])
        }
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        logger.warning("無法向 central-iam 取得 edutrack:admin 名單，改用本地員工名冊的 HR")
        return {
            str(employee["employeeId"]).strip().lower()
            for employee in edutrack_db.list_employees()
            if employee.get("role") == "hr" and employee.get("status") != "停用"
        }


def _hours(value) -> str:
    return f"{float(value or 0):g}"


def notify_review_requested(record: dict) -> None:
    """同仁送出申報 → 通知所有 edutrack:admin（不含申報人本人）。"""
    submitter = str(record["employeeId"]).strip().lower()
    message = (
        f"{record['employeeName']}（{record['employeeId']}）申報「{record['title']}」"
        f"{_hours(record['totalHours'])} 小時，待審核。"
    )
    for username in sorted(_admin_usernames() - {submitter}):
        _send({
            "username": username,
            # external_ref 在 central-iam 綁定單一收件人，所以每位 HR 各一筆
            "external_ref": f"review-request:{record['recordId']}:{username}",
            "category": "edutrack_review_request",
            "title": "新的教育訓練時數審核申請",
            "message": message,
            "target_path": REVIEW_TARGET_PATH,
        })


def notify_submission_requested(records: list[dict]) -> None:
    """新版多筆申報單：在中央通知中心只產生一則案件摘要。"""
    if not records:
        return
    first = records[0]
    submitter = str(first["employeeId"]).strip().lower()
    total = sum(float(record.get("totalHours") or 0) for record in records)
    submission_id = first.get("submissionId") or first["recordId"]
    message = (
        f"{first['employeeName']}（{first['employeeId']}）申報 {len(records)} 筆訓練、"
        f"共 {_hours(total)} 小時，待審核。"
    )
    for username in sorted(_admin_usernames() - {submitter}):
        _send({
            "username": username,
            "external_ref": f"review-request:{submission_id}:{username}",
            "category": "edutrack_review_request",
            "title": "新的教育訓練時數審核申請",
            "message": message,
            "target_path": REVIEW_TARGET_PATH,
        })


def notify_review_result(record: dict) -> None:
    """HR 核准／駁回 → 通知申報人（HR 審自己的申報則不必通知）。"""
    employee_id = str(record["employeeId"]).strip()
    if str(record.get("reviewerId") or "").strip().upper() == employee_id.upper():
        return
    approved = record["status"] == "approved"
    partial = record["status"] == "partial"
    reviewer = record.get("reviewerName") or record.get("reviewerId") or "HR"
    if approved:
        message = f"您申報的「{record['title']}」（{_hours(record['totalHours'])} 小時）已由 {reviewer} 核准。"
    elif partial:
        message = (
            f"您申報的「{record['title']}」（{_hours(record['totalHours'])} 小時）"
            f"已由 {reviewer} 部分認可 {_hours(record.get('approvedHours'))} 小時。"
        )
    else:
        message = f"您申報的「{record['title']}」已被 {reviewer} 駁回。"
    comment = str(record.get("reviewComment") or "").strip()
    if comment:
        message += f"{'備註' if approved else '原因'}：{comment}"
    _send({
        "username": employee_id.lower(),
        "external_ref": f"review-result:{record['recordId']}",
        "category": "edutrack_review_approved" if approved else "edutrack_review_rejected",
        "title": "教育訓練時數審核通過" if approved else ("教育訓練時數部分認可" if partial else "教育訓練時數審核未通過"),
        "message": message,
        "target_path": HOME_TARGET_PATH,
    })


def notify_review_results(records: list[dict]) -> None:
    """新版批次審核仍沿用既有中央通知格式；每筆使用自己的冪等鍵。"""
    for record in records:
        notify_review_result(record)
