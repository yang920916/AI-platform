import hashlib
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi import Request
from iam.config import IAM_ADMIN_ONLY_CLIENTS, IAM_ADMIN_ROLE, IAM_CLIENT_ID, IAM_SUPER_ADMIN_ROLE, SESSION_IDLE_TIMEOUT
from iam.templates_common import account_page
from iam.db import db
from iam.security import utc_now


def user_from_session(request: Request):
    token = request.cookies.get("iam_session")
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    now = utc_now()
    with db() as conn:
        row = conn.execute(
            """
            SELECT users.* FROM sessions
            JOIN users ON users.id=sessions.user_id
            WHERE sessions.token_hash=? AND sessions.expires_at>?
              AND sessions.last_seen_at>? AND sessions.revoked_reason IS NULL
              AND users.active=1 AND users.deleted_at IS NULL
            """,
            (token_hash, now, now - SESSION_IDLE_TIMEOUT),
        ).fetchone()
        if row:
            # 只要這個 session 通過驗證，就代表使用者還在用——更新最後活動
            # 時間，讓閒置逾時判斷跟帳號管理頁面看到的都是最新狀態。忘記
            # 登出但真的沒在用的 session，之後就會因為這個時間太舊而被
            # 上面的 WHERE 條件擋下來、視為已登出。
            conn.execute(
                "UPDATE sessions SET last_seen_at=? WHERE token_hash=?",
                (now, token_hash),
            )
    return row


def session_is_valid_without_touch(request: Request) -> bool:
    """驗證登入但不更新 last_seen_at，專供自動輪詢使用。

    /api/queue-summary 每 6 秒自動呼叫一次；若走 user_from_session()，只要
    使用者把分頁開著就會被當成持續操作、永遠不會觸發閒置逾時。狀態列輪詢
    不算人的互動，所以只查既有 session 是否仍有效，不延長它的活動時間。
    """
    token = request.cookies.get("iam_session")
    if not token:
        return False
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    now = utc_now()
    with db() as conn:
        row = conn.execute(
            """
            SELECT 1 FROM sessions
            JOIN users ON users.id=sessions.user_id
            WHERE sessions.token_hash=? AND sessions.expires_at>?
              AND sessions.last_seen_at>? AND sessions.revoked_reason IS NULL
              AND users.active=1 AND users.deleted_at IS NULL
            """,
            (token_hash, now, now - SESSION_IDLE_TIMEOUT),
        ).fetchone()
    return bool(row)


def force_password_change_redirect(user):
    """使用者若還帶著 must_change_password 旗標（管理者建立的初始帳號、批次
    匯入帳號都會預設打開），一律擋回《修改密碼》頁面，直到密碼變更完成
    為止——避免有人拿著初始密碼就直接進到 /portal 或其他系統。change_
    password() 成功後會清空這個旗標，並強制重新登入（見該函式）。"""
    if user and user["must_change_password"]:
        return RedirectResponse("/security", status_code=303)
    return None


def iam_roles_for(user_id: str) -> set[str]:
    """使用者在中央平台自己（IAM_CLIENT_ID）身上擁有的角色，跟其他系統的角色分開存放。"""
    with db() as conn:
        rows = conn.execute(
            "SELECT role FROM user_roles WHERE user_id=? AND client_id=?", (user_id, IAM_CLIENT_ID)
        ).fetchall()
    return {row["role"] for row in rows}


def user_has_client_access(user_id: str, client_id: str) -> bool:
    """Return whether the user has at least one role for an OAuth client.

    The portal and the OAuth authorization endpoint must use the same source of
    truth.  Hiding an application card is only a presentation detail; this
    server-side check is what prevents a user from bypassing the portal by
    opening a downstream system URL directly.

    IAM_ADMIN_ONLY_CLIENTS（例如資料庫總覽）沒有自己的角色：只要使用者是中央
    平台管理者（iam:admin／iam:super_admin）就有權限，其他人一律沒有。
    """
    if client_id in IAM_ADMIN_ONLY_CLIENTS:
        return bool(iam_roles_for(user_id) & {IAM_SUPER_ADMIN_ROLE, IAM_ADMIN_ROLE})
    with db() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_roles WHERE user_id=? AND client_id=? LIMIT 1",
            (user_id, client_id),
        ).fetchone()
    return bool(row)


def require_iam_role(request: Request, allowed_roles: set[str]):
    user = user_from_session(request)
    if not user or not iam_roles_for(user["id"]) & allowed_roles:
        return None
    return user


def admin_forbidden_or_login(request: Request):
    if not user_from_session(request):
        return RedirectResponse("/login", status_code=303)
    return HTMLResponse(
        account_page("權限不足", "<h1>權限不足</h1><p class='error'>您沒有權限檢視此頁面。</p><a class='button' href='/portal'>返回系統總覽</a>"),
        status_code=403,
    )
