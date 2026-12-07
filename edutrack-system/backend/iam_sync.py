"""從中央 IAM 補員工電子郵件（以及本名／綽號）。

中央 IAM 是全公司唯一的人員資料來源（信箱、本名 legal_name、顯示名稱 name）。
EduTrack 的員工名冊只「補空白」，不覆蓋 HR 已經填好的資料：

- 電子郵件：EduTrack 這邊是空白（或格式不正確）、IAM 有有效信箱 → 補上。
  兩邊都有但不同 → 保留 EduTrack 的，只回報為「差異」，讓 HR 決定。
- 姓名：IAM 的 legal_name 是本名，name 是使用者可自行修改的顯示名稱（多半是綽號）。
  名冊上的 name 還是占位值（空白、等於工號，或等於 IAM 顯示名稱而本名不同）時，改成本名；
  顯示名稱存進 nickname（綽號）。HR 已經填過、與 IAM 顯示名稱不同的姓名一律不動。

觸發方式：
1. SSO 登入時，用 /userinfo 的資料補「這位自己」（apply_login_identity）。
2. HR 登入時在背景補全公司（sync_throttled，10 分鐘內最多一次）。
3. 同仁時數與課程指標頁的「從中央 IAM 補 Email」按鈕（sync_from_iam，立即執行）。

只更新 EduTrack 名冊裡已存在的員工，不會因同步而新增員工（員工在第一次 SSO 登入或
HR 匯入時才會建檔）。
"""

import logging
import re
import threading
import time

import httpx

from backend.config import config
from backend.database import _utc_now_iso, edutrack_db

logger = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MIN_INTERVAL_SECONDS = 600
TIMEOUT_SECONDS = 10
NICKNAME_MAX = 40

_last_run = 0.0
_run_lock = threading.Lock()


class IamSyncError(Exception):
    """中央 IAM 連不上或回應不正確。訊息可直接顯示給 HR。"""


def _valid_email(value: str) -> bool:
    return bool(EMAIL_RE.fullmatch(value))


def plan_identity(emp: dict, legal_name: str, display_name: str, email: str) -> tuple[dict, dict]:
    """依 IAM 的資料算出要補哪些欄位（純函式，不碰資料庫）。

    emp：employees 資料列（employee_id、name、nickname、email）。
    回傳 (updates, flags)：updates 是要寫入的欄位（name／nickname／email），
    flags 說明發生了什麼（emailFilled／emailConflict／nameFixed／nicknameFilled）。
    """
    updates: dict = {}
    flags = {"emailFilled": False, "emailConflict": False, "nameFixed": False, "nicknameFilled": False}

    iam_email = str(email or "").strip().lower()
    cur_email = str(emp.get("email") or "").strip()
    if _valid_email(iam_email):
        if not cur_email or not _valid_email(cur_email):
            updates["email"] = iam_email
            flags["emailFilled"] = True
        elif cur_email.lower() != iam_email:
            flags["emailConflict"] = True

    legal = str(legal_name or "").strip()
    display = str(display_name or "").strip()
    name = str(emp.get("name") or "").strip()
    employee_id = str(emp.get("employee_id") or "").strip()
    # 占位值：空白、等於工號（匯入時自動建檔），或等於 IAM 顯示名稱而 IAM 另有不同的本名
    placeholder = name in ("", employee_id) or bool(display and name == display and legal and legal != display)
    final_name = name
    if legal and legal != name and legal != employee_id and placeholder:
        updates["name"] = legal
        flags["nameFixed"] = True
        final_name = legal

    nickname = str(emp.get("nickname") or "").strip()
    if display and display != final_name and display != employee_id and not nickname:
        updates["nickname"] = display[:NICKNAME_MAX]
        flags["nicknameFilled"] = True
    return updates, flags


def _apply(conn, employee_id: str, updates: dict) -> None:
    if not updates:
        return
    columns = [c for c in ("name", "nickname", "email") if c in updates]
    assignments = ", ".join(f"{c}=?" for c in columns)
    conn.execute(
        f"UPDATE employees SET {assignments}, updated_at=? WHERE employee_id=?",
        tuple(updates[c] for c in columns) + (_utc_now_iso(), employee_id),
    )


def apply_login_identity(employee_id: str, legal_name: str, display_name: str, email: str) -> dict:
    """SSO 登入時補「這位自己」的信箱／本名／綽號（/userinfo 的快照）。"""
    with edutrack_db.connect() as conn:
        emp = conn.execute(
            "SELECT employee_id, name, nickname, email FROM employees WHERE employee_id=?", (employee_id,)
        ).fetchone()
        if not emp:
            return {}
        updates, flags = plan_identity(emp, legal_name, display_name, email)
        _apply(conn, employee_id, updates)
    return flags


def fetch_iam_users() -> list[dict]:
    """POST /api/client-users：回傳「在 EduTrack 有任何角色」的帳號（含 email、legal_name）。
    沿用 EduTrack 既有的 OAuth client_id／client_secret（與通知中心相同的伺服器對伺服器呼叫）。"""
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/client-users",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret},
            timeout=TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise IamSyncError("無法連到中央 IAM，請稍後再試") from exc
    if response.status_code in (401, 403):
        raise IamSyncError("中央 IAM 拒絕 EduTrack 的憑證（EDUTRACK_IAM_CLIENT_SECRET 是否正確？）")
    if response.status_code != 200:
        raise IamSyncError(f"中央 IAM 回應異常（HTTP {response.status_code}）")
    try:
        users = response.json().get("users", [])
    except (ValueError, AttributeError) as exc:
        raise IamSyncError("中央 IAM 回應格式不正確") from exc
    if not isinstance(users, list):
        raise IamSyncError("中央 IAM 回應格式不正確")
    return users


def apply_iam_users(users: list[dict]) -> dict:
    """把 IAM 人員資料補進名冊（整批在同一個交易內）。回傳給 HR 看的彙總。"""
    by_id: dict[str, dict] = {}
    for user in users:
        username = str(user.get("preferred_username") or "").strip().upper()
        if username and user.get("active", True):
            by_id[username] = user

    result = {
        "checked": 0, "matched": 0, "emailFilled": 0, "emailConflicts": 0, "conflictSamples": [],
        "emailStillMissing": 0, "missingSamples": [], "notInIam": 0, "namesFixed": 0, "nicknamesFilled": 0,
    }
    with edutrack_db.connect() as conn:
        rows = conn.execute(
            "SELECT employee_id, name, nickname, email, status FROM employees ORDER BY employee_id"
        ).fetchall()
        for emp in rows:
            result["checked"] += 1
            user = by_id.get(str(emp["employee_id"]).upper())
            email_after = str(emp.get("email") or "").strip()
            if user is None:
                result["notInIam"] += 1
            else:
                result["matched"] += 1
                updates, flags = plan_identity(
                    emp, user.get("legal_name") or "", user.get("name") or "", user.get("email") or ""
                )
                _apply(conn, emp["employee_id"], updates)
                if flags["emailFilled"]:
                    result["emailFilled"] += 1
                    email_after = updates["email"]
                if flags["emailConflict"]:
                    result["emailConflicts"] += 1
                    if len(result["conflictSamples"]) < 10:
                        result["conflictSamples"].append({
                            "employeeId": emp["employee_id"], "name": updates.get("name") or emp["name"],
                            "local": emp["email"], "iam": str(user.get("email") or "").strip().lower(),
                        })
                result["namesFixed"] += int(flags["nameFixed"])
                result["nicknamesFilled"] += int(flags["nicknameFilled"])
            if emp["status"] != "停用" and not _valid_email(email_after):
                result["emailStillMissing"] += 1
                if len(result["missingSamples"]) < 20:
                    result["missingSamples"].append(
                        {"employeeId": emp["employee_id"], "name": emp["name"], "inIam": user is not None}
                    )
    return result


def sync_from_iam() -> dict:
    """立即執行一次全公司同步；IAM 連不上時丟 IamSyncError。"""
    return apply_iam_users(fetch_iam_users())


def sync_throttled() -> dict | None:
    """背景用：10 分鐘內最多跑一次（HR 每次登入都會觸發，不必每次都打 IAM）；失敗只記 log。"""
    global _last_run
    with _run_lock:
        now = time.monotonic()
        if _last_run and now - _last_run < MIN_INTERVAL_SECONDS:
            return None
        _last_run = now
    try:
        return sync_from_iam()
    except IamSyncError as exc:
        logger.warning("背景同步中央 IAM 員工資料失敗：%s", exc)
        return None
    except Exception:  # 背景工作不能影響登入
        logger.exception("背景同步中央 IAM 員工資料發生未預期錯誤")
        return None
