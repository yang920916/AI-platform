"""Central IAM notification client for the request portal.

Notifications are sent on daemon threads so a temporarily unavailable IAM does
not delay or roll back the request operation that triggered them.  Central IAM
deduplicates each event by ``external_ref``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


logger = logging.getLogger(__name__)

IAM_INTERNAL_URL = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
CLIENT_ID = os.getenv("REQUEST_PORTAL_CLIENT_ID", "internal-request-portal")
CLIENT_SECRET = os.getenv("REQUEST_PORTAL_CLIENT_SECRET", "")
ENABLED = os.getenv("CENTRAL_NOTIFICATIONS_ENABLED", "true").lower() == "true"
TIMEOUT_SECONDS = max(1, int(os.getenv("CENTRAL_NOTIFICATION_TIMEOUT_SECONDS", "3")))
ATTEMPTS = 3
ADMIN_ROLE = "request:admin"
MESSAGE_MAX_LENGTH = 1200


def dispatch(callback, *args) -> None:
    """Run a best-effort notification task without delaying the HTTP response."""
    if not ENABLED:
        return
    if not CLIENT_SECRET:
        logger.warning("中央通知未送出：REQUEST_PORTAL_CLIENT_SECRET 未設定")
        return

    def run_safely() -> None:
        try:
            callback(*args)
        except Exception:
            logger.exception("中央通知背景工作執行失敗")

    threading.Thread(target=run_safely, daemon=True).start()


def _post_json(path: str, body: dict, *, form: bool = False) -> dict | None:
    if form:
        data = urllib.parse.urlencode(body).encode()
        content_type = "application/x-www-form-urlencoded"
    else:
        data = json.dumps(body, ensure_ascii=False).encode()
        content_type = "application/json"
    request = urllib.request.Request(
        f"{IAM_INTERNAL_URL}{path}",
        data=data,
        headers={"Content-Type": content_type},
    )
    for attempt in range(ATTEMPTS):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            if 400 <= exc.code < 500:
                logger.warning("central-iam 拒絕通知請求 %s（HTTP %s）", path, exc.code)
                return None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            pass
        if attempt + 1 < ATTEMPTS:
            time.sleep(0.5 * (attempt + 1))
    logger.warning("通知請求 %s 送不到 central-iam，已放棄", path)
    return None


def _credentials() -> dict[str, str]:
    return {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}


def _admin_usernames() -> set[str]:
    response = _post_json("/api/client-users", _credentials(), form=True)
    if not response:
        return set()
    return {
        str(user.get("preferred_username") or "").strip().lower()
        for user in response.get("users", [])
        if user.get("active") and ADMIN_ROLE in (user.get("roles") or [])
    } - {""}


def _send(payload: dict) -> bool:
    body = {**_credentials(), "action_type": "none", **payload}
    body["message"] = str(body["message"])[:MESSAGE_MAX_LENGTH]
    delivered = _post_json("/internal/notifications", body) is not None
    if delivered:
        logger.info(
            "中央通知已送出：%s -> %s",
            body.get("external_ref", ""),
            body.get("username") or body.get("user_id", ""),
        )
    return delivered


def _target_path(request_id: int) -> str:
    return f"/?request={request_id}"


def notify_request_created(item: dict, submitter_username: str) -> None:
    submitter = submitter_username.strip().lower()
    message = (
        f"{item['requester']}（{item['department']}）提出「{item['title']}」，"
        f"編號 {item['request_no']}，等待初步確認。"
    )
    for username in sorted(_admin_usernames() - {submitter}):
        _send({
            "username": username,
            "external_ref": f"request-created:{item['id']}:{username}",
            "category": "request_created",
            "title": "新的需求提報",
            "message": message,
            "target_path": _target_path(item["id"]),
        })


def notify_status_changed(
    item: dict,
    previous_status: str,
    event_time: str,
    reply: str = "",
) -> None:
    """Tell the requester about a status change and/or a new 管理部 reply.

    ``reply`` is the reply 管理部 wrote on this save (empty when the saved reply
    did not change), so an old reply is not repeated under every later status.
    """
    recipient = str(item["requester_username"]).strip().lower()
    if not recipient:
        return
    if previous_status == item["status"]:
        message = f"{item['request_no']}「{item['title']}」管理部有新的回覆。"
    else:
        message = f"{item['request_no']}「{item['title']}」：{previous_status} → {item['status']}。"
    note = str(item.get("supplement_note") or "").strip()
    if item["status"] == "待補資料" and note:
        message += f" 請補充：{note}"
    elif reply:
        message += f" 管理部回覆：{reply}"
    _send({
        "username": recipient,
        "external_ref": f"request-status:{item['id']}:{event_time}",
        "category": "request_status",
        "title": "需求狀態已更新",
        "message": message,
        "target_path": _target_path(item["id"]),
    })


def notify_requester_replied(item: dict, submitter_username: str, message_id: int, body: str, attachment_count: int) -> None:
    """Tell every admin that the requester answered (text and/or files)."""
    submitter = submitter_username.strip().lower()
    snippet = body if len(body) <= 120 else f"{body[:120]}…"
    detail = "".join([snippet, f"（附 {attachment_count} 個檔案）" if attachment_count else ""])
    message = f"{item['requester']} 回覆了 {item['request_no']}「{item['title']}」" + (f"：{detail}" if detail else "。")
    for username in sorted(_admin_usernames() - {submitter}):
        _send({
            "username": username,
            "external_ref": f"request-replied:{item['id']}:{message_id}:{username}",
            "category": "request_replied",
            "title": "提報人回覆了需求",
            "message": message,
            "target_path": _target_path(item["id"]),
        })


def notify_supplement_completed(item: dict, submitter_username: str, event_time: str) -> None:
    submitter = submitter_username.strip().lower()
    message = f"{item['requester']} 已完成 {item['request_no']}「{item['title']}」的補件並重新送出。"
    for username in sorted(_admin_usernames() - {submitter}):
        _send({
            "username": username,
            "external_ref": f"request-supplemented:{item['id']}:{event_time}:{username}",
            "category": "request_supplemented",
            "title": "需求補件已完成",
            "message": message,
            "target_path": _target_path(item["id"]),
        })


# ── 付費 AI 工具申請 ─────────────────────────────────────────────────


def _ai_target_path(application_id: int) -> str:
    return f"/?ai={application_id}"


def notify_ai_application_submitted(item: dict, submitter_username: str, history_id: int, resubmitted: bool) -> None:
    """A new (or edited and resubmitted) AI-tool application is waiting for 管理部."""
    submitter = submitter_username.strip().lower()
    verb = "修改後重新送審" if resubmitted else "提出"
    message = (
        f"{item['applicant_name']}（{item['department']}）{verb}付費 AI 工具申請「{item['plan_label']}」，"
        f"編號 {item['application_no']}，等待審核。"
    )
    for username in sorted(_admin_usernames() - {submitter}):
        _send({
            "username": username,
            "external_ref": f"ai-application-submitted:{item['id']}:{history_id}:{username}",
            "category": "ai_application_submitted",
            "title": "付費 AI 工具申請待審核",
            "message": message,
            "target_path": _ai_target_path(item["id"]),
        })


def notify_ai_application_updated(item: dict, history_id: int, explanation: str = "") -> None:
    """Tell the applicant about a review result, a 補件 request or the account being set up."""
    recipient = str(item["applicant_username"]).strip().lower()
    if not recipient:
        return
    message = f"{item['application_no']}「{item['plan_label']}」目前狀態：{item['status_label']}。"
    if explanation:
        message += f" 管理部說明：{explanation}"
    _send({
        "username": recipient,
        "external_ref": f"ai-application-status:{item['id']}:{history_id}",
        "category": "ai_application_status",
        "title": "付費 AI 工具申請進度更新",
        "message": message,
        "target_path": _ai_target_path(item["id"]),
    })


def notify_ai_applicant_replied(item: dict, submitter_username: str, message_id: int, body: str, has_attachment: bool) -> None:
    """Tell every admin that the applicant answered the 補件 conversation."""
    submitter = submitter_username.strip().lower()
    snippet = body if len(body) <= 120 else f"{body[:120]}…"
    detail = "".join([snippet, "（附 1 個檔案）" if has_attachment else ""])
    message = f"{item['applicant_name']} 回覆了付費 AI 工具申請 {item['application_no']}" + (f"：{detail}" if detail else "。")
    for username in sorted(_admin_usernames() - {submitter}):
        _send({
            "username": username,
            "external_ref": f"ai-application-replied:{item['id']}:{message_id}:{username}",
            "category": "ai_application_replied",
            "title": "申請人回覆了補件",
            "message": message,
            "target_path": _ai_target_path(item["id"]),
        })
