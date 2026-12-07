import hashlib
import html
import logging
from fastapi.responses import HTMLResponse
from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from iam.config import (
    PASSWORD_MIN_LENGTH,
    PASSWORD_RESET_REQUESTS_PER_ACCOUNT_PER_HOUR,
    PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR,
)
from iam.templates_common import account_page
from iam.audit import audit
from iam.db import db
from iam.mailer import build_password_changed_mail, deliver, log_mail, mail_is_enabled, resolve_sender
from iam.security import form_data, form_token, hash_password, password_policy_error, utc_now, verify_form_token


router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/register", response_class=HTMLResponse)
def register_page():
    return HTMLResponse(account_page(
        "建立帳號",
        "<h1>無法自行建立帳號</h1><p>公司帳號統一由系統管理員建立；如需帳號，請聯絡管理員協助。</p><div class='links'><a href='/login'>返回中央登入</a></div>",
    ), status_code=404)


@router.post("/register", response_class=HTMLResponse)
async def register(request: Request):
    raise HTTPException(status_code=404, detail="Self registration is disabled")


@router.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page():
    csrf = form_token("forgot-password")
    return account_page(
        "忘記密碼",
        f"""
        <div class="brand">ACCOUNT RECOVERY</div><h1>忘記密碼</h1>
        <p class="muted">請輸入您的帳號／員工編號，提出重設密碼申請。管理者完成身分確認後，會提供您一次性重設連結。</p>
        <form method="post" action="/forgot-password">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
        <label for="username">帳號／員工編號</label>
        <input id="username" name="username" autocomplete="username" placeholder="請輸入帳號" required autofocus>
        <button type="submit">提出申請</button>
        </form>
        <div class="links"><a href="/login">返回中央登入</a></div>
        """,
    )


@router.post("/forgot-password", response_class=HTMLResponse)
async def forgot_password(request: Request):
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "forgot-password"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    username = data.get("username", "").strip().lower()
    # 這裡才是真正把「申請重設密碼」這件事記下來的地方——之前只有寫審計
    # 紀錄，沒有留下任何狀態，管理者在帳號管理頁面根本無從得知「這個帳號
    # 剛剛提出過申請」，等於管理者的核發按鈕永遠可以對任何帳號按。不管
    # 帳號存不存在、是否啟用中，都回一樣的訊息，避免被拿來測試帳號是否
    # 存在；只有真的找到啟用中帳號時才會實際寫入申請時間。
    source_ip = request.client.host if request.client else None
    with db() as conn:
        # 同一個來源 IP 一小時內的申請次數上限：超過時畫面照樣顯示同一則訊息
        # （不讓人從回應差異判斷有沒有被限流或帳號是否存在），但不再留下
        # 待核准紀錄，避免管理者的待處理清單被灌爆。
        recent_ip_requests = conn.execute(
            "SELECT COUNT(*) AS n FROM audit_logs WHERE event='password_reset_requested' AND source_ip=? AND created_at>?",
            (source_ip, utc_now() - 3600),
        ).fetchone()["n"] if source_ip else 0
        recent_account_requests = conn.execute(
            "SELECT COUNT(*) AS n FROM audit_logs WHERE event='password_reset_requested' AND username=? AND created_at>?",
            (username, utc_now() - 3600),
        ).fetchone()["n"] if username else 0
        rate_limited = (
            recent_ip_requests >= PASSWORD_RESET_REQUESTS_PER_IP_PER_HOUR
            or recent_account_requests >= PASSWORD_RESET_REQUESTS_PER_ACCOUNT_PER_HOUR
        )
        user = None if rate_limited else conn.execute(
            "SELECT id FROM users WHERE username=? AND active=1 AND deleted_at IS NULL", (username,)
        ).fetchone()
        if user:
            conn.execute("UPDATE users SET password_reset_requested_at=? WHERE id=?", (utc_now(), user["id"]))
    if rate_limited:
        audit("password_reset_rate_limited", False, request, username, detail="request frequency limit exceeded")
    else:
        audit("password_reset_requested", True, request, username, detail="admin-assisted reset requested")
    # 同一則訊息涵蓋所有情況（帳號不存在、沒有登記信箱、已登記信箱），不
    # 透露帳號或信箱的狀態。
    return account_page(
        "已收到申請",
        "<h1>已收到申請</h1><p>若帳號存在，管理者核准後，重設連結會寄到您登記的公司信箱，請留意收信；"
        "若尚未登記信箱，管理者會另行交付連結。</p><p><a href='/'>返回中央 IAM</a></p>",
    )


def reset_token_user(raw_token: str):
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    with db() as conn:
        return conn.execute(
            """
            SELECT password_reset_tokens.*, users.username
            FROM password_reset_tokens JOIN users ON users.id=password_reset_tokens.user_id
            WHERE token_hash=? AND used_at IS NULL AND expires_at>? AND users.active=1 AND users.deleted_at IS NULL
            """,
            (token_hash, utc_now()),
        ).fetchone()


@router.get("/reset-password", response_class=HTMLResponse)
def reset_password_page(token: str):
    if not reset_token_user(token):
        return HTMLResponse(account_page("連結無效", "<h1>重設連結無效</h1><p class='error'>連結不存在、已使用或已逾期。</p><p><a href='/forgot-password'>重新申請</a></p>"), status_code=400)
    csrf = form_token("reset-password")
    return account_page(
        "重設密碼",
        f"""
        <h1>設定新密碼</h1>
        <form method="post" action="/reset-password">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
        <input type="hidden" name="token" value="{html.escape(token)}">
        <label for="password">新密碼</label>
        <input id="password" name="password" type="password" minlength="{PASSWORD_MIN_LENGTH}" autocomplete="new-password" required autofocus>
        <label for="password_confirm">再次輸入新密碼</label>
        <input id="password_confirm" name="password_confirm" type="password" minlength="{PASSWORD_MIN_LENGTH}" autocomplete="new-password" required>
        <button type="submit">更新密碼</button></form>
        """,
    )


@router.post("/reset-password", response_class=HTMLResponse)
async def reset_password(request: Request):
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), "reset-password"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    token = data.get("token", "")
    token_row = reset_token_user(token)
    if not token_row:
        return HTMLResponse(account_page("連結無效", "<h1>重設連結無效</h1><p class='error'>連結不存在、已使用或已逾期。</p>"), status_code=400)
    password = data.get("password", "")
    error = password_policy_error(password)
    if error or password != data.get("password_confirm", ""):
        message = error or "兩次輸入的密碼不一致。"
        return HTMLResponse(account_page("重設失敗", f"<h1>重設失敗</h1><p class='error'>{html.escape(message)}</p><p><a href='/reset-password?token={html.escape(token)}'>返回</a></p>"), status_code=400)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db() as conn:
        # 跟 /oauth/token 的 authorization code 一樣：前面 reset_token_user()
        # 只是先做一次快速檢查，真正決定「這個連結能不能用」的是這支 UPDATE
        # 本身——WHERE 條件多加 used_at IS NULL，兩個並發請求用同一個連結
        # 重設密碼時，只有先取得資料列鎖的一個能真的把 used_at 改成非 NULL，
        # 另一個 rowcount 會是 0，藉此擋下重放，而不是讓兩邊都能各自把密碼
        # 改成不同的值。
        now = utc_now()
        claim = conn.execute(
            """
            UPDATE password_reset_tokens AS token
            SET used_at=?
            FROM users
            WHERE token.token_hash=? AND token.used_at IS NULL AND token.expires_at>?
              AND users.id=token.user_id AND users.active=1 AND users.deleted_at IS NULL
            """,
            (now, token_hash, now),
        )
        if claim.rowcount == 0:
            return HTMLResponse(account_page("連結無效", "<h1>重設連結無效</h1><p class='error'>連結不存在、已使用或已逾期。</p>"), status_code=400)
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(password), token_row["user_id"]))
        conn.execute("DELETE FROM sessions WHERE user_id=?", (token_row["user_id"],))
    audit("password_reset_completed", True, request, token_row["username"], detail="all sessions revoked")
    if mail_is_enabled():
        try:
            await run_in_threadpool(
                _send_password_changed_notice, str(token_row["user_id"]), token_row.get("issued_by")
            )
        except Exception:
            # 通知信寄不出去不能讓使用者看到「重設失敗」——密碼其實已經改好了。
            logger.exception("寄送密碼已變更通知失敗")
    return account_page("密碼更新完成", "<h1>密碼更新完成</h1><p>所有舊登入狀態已失效，請回到應用系統重新登入。</p><p><a href='/'>返回中央 IAM</a></p>")


def _send_password_changed_notice(user_id: str, issued_by_user_id) -> None:
    """密碼重設完成後，通知本人信箱。寄件者沿用當初核准這張連結的管理者；
    找不到（命令列核發、管理者已刪除或沒有信箱）時，若設定了固定寄件帳號
    就用它，否則不寄、只留下略過紀錄。"""
    with db() as conn:
        target = conn.execute(
            "SELECT id, username, display_name, legal_name, email FROM users WHERE id=?", (user_id,)
        ).fetchone()
        approver = (
            conn.execute(
                "SELECT id, username, display_name, legal_name, email FROM users WHERE id=?", (issued_by_user_id,)
            ).fetchone()
            if issued_by_user_id
            else None
        )
    if not target or not target["email"]:
        return
    from_addr, from_name = resolve_sender(approver, allow_fixed_fallback=True)
    if not from_addr:
        log_mail(
            "password_changed", recipient_user_id=target["id"], to_addr=target["email"],
            sender_user_id=approver["id"] if approver else None, status="skipped", detail="找不到可用的寄件信箱",
        )
        return
    approver_name = (approver["legal_name"] or approver["display_name"] or approver["username"]) if approver else "系統管理者"
    subject, text_body, html_body = build_password_changed_mail(
        display_name=target["legal_name"] or target["display_name"], username=target["username"], approver_name=approver_name
    )
    deliver(
        "password_changed", recipient=target, to_addr=target["email"], sender_user=approver,
        from_addr=from_addr, from_name=from_name, subject=subject, text_body=text_body, html_body=html_body,
    )
