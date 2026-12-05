import hashlib
import hmac
import html
import json
import secrets
from urllib.parse import urlparse
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi import APIRouter, HTTPException, Request
from iam.config import ADMIN_ROLE_ONLY_CLIENTS, COOKIE_SECURE, IAM_ADMIN_ONLY_CLIENTS, ISSUER, LOGIN_LOCKOUT_MAX_ATTEMPTS, LOGIN_LOCKOUT_WINDOW_SECONDS, LOGOUT_COOKIE_NAMES, SESSION_TTL, SINGLE_DEVICE_LOGIN, TOKEN_TTL
from iam.templates_common import account_page, login_page_html, support_contact_list_html
from iam.audit import audit
from iam.security import b64url, decode_jwt, form_data, sign_jwt, utc_now, verify_form_token, verify_password
from iam.db import db
from iam.departments import department_path
from iam.oauth_clients import get_client, issue_code, redirect_with_code, validate_authorize_params
from iam.session import iam_roles_for, user_from_session, user_has_client_access


router = APIRouter()


def client_access_forbidden(client) -> HTMLResponse:
    client_name = html.escape(client["name"] or client["client_id"])
    if client["client_id"] in IAM_ADMIN_ONLY_CLIENTS:
        # 沒有自己的角色可以授予，只有中央平台管理者能進——叫一般使用者「請管理員
        # 開通」是說不通的。
        reason = f"{client_name}僅限中央平台管理者使用，一般帳號無法申請開通。"
    elif client["client_id"] in ADMIN_ROLE_ONLY_CLIENTS:
        reason = f"{client_name}僅限管理者使用，需由系統管理員另外授權。"
    else:
        reason = f"您沒有使用 {client_name} 的權限，請洽系統管理員協助開通。"
    return HTMLResponse(
        account_page(
            "權限不足",
            f"<h1>權限不足</h1><p class='error'>{reason}</p>{support_contact_list_html()}<a class='button' href='/portal'>返回系統總覽</a>",
        ),
        status_code=403,
    )


@router.get("/.well-known/openid-configuration")
def discovery():
    return {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/oauth/token",
        "userinfo_endpoint": f"{ISSUER}/userinfo",
        "end_session_endpoint": f"{ISSUER}/logout",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["HS256"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": ["openid", "profile", "roles"],
    }


@router.get("/authorize", response_class=HTMLResponse)
def authorize(
    request: Request,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str = "S256",
    scope: str = "openid profile roles",
    nonce: str = "",
    response_type: str = "code",
):
    client = validate_authorize_params(client_id, redirect_uri, code_challenge)
    if response_type != "code" or code_challenge_method != "S256":
        raise HTTPException(status_code=400, detail="Unsupported authorization request")
    user = user_from_session(request)
    if user and user["must_change_password"]:
        # 已經有 central-iam session，但還沒完成強制變更密碼——不核發授權碼
        # 讓使用者直接進到下游系統，先導去修改密碼頁面（理由同 /login）。
        return RedirectResponse("/security", status_code=303)
    if user:
        if not user_has_client_access(user["id"], client_id):
            audit("authorize", False, request, user["username"], client_id, "client access denied")
            return client_access_forbidden(client)
        code = issue_code(user["id"], client_id, redirect_uri, scope, nonce, code_challenge)
        audit("authorize", True, request, user["username"], client_id)
        return redirect_with_code(redirect_uri, code, state)
    hidden = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": scope,
        "nonce": nonce,
        "code_challenge": code_challenge,
    }
    hidden_inputs = "".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
        for k, v in hidden.items()
    )
    return login_page_html(hidden_inputs)


@router.get("/login", response_class=HTMLResponse)
def login_entry(notice: str = ""):
    return login_page_html(portal_login=True, notice=notice)


@router.post("/login")
async def login(request: Request):
    data = await form_data(request)
    portal_login = data.get("portal_login") == "1"
    if portal_login and not verify_form_token(data.get("csrf_token", ""), "portal-login"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    required = ("username", "password", "client_id", "redirect_uri", "state", "code_challenge")
    if not portal_login and any(not data.get(item) for item in required):
        raise HTTPException(status_code=400, detail="Missing login parameters")
    if not portal_login:
        oauth_client = validate_authorize_params(data["client_id"], data["redirect_uri"], data["code_challenge"])
    username = data["username"].strip().lower()
    with db() as conn:
        # 已軟刪除的帳號直接當作查無此帳號處理（落入下面「帳號或密碼錯誤」
        # 的通用訊息），不特別提示「已刪除」，避免洩漏這個帳號曾經存在過。
        user = conn.execute("SELECT * FROM users WHERE username=? AND deleted_at IS NULL", (username,)).fetchone()
        # 這裡不看 deleted_at：只有「這個帳號從來沒被建立過」才提示查無此帳號，
        # 曾經存在但被軟刪除的帳號，還是走下面「帳號或密碼錯誤」的通用訊息。
        account_never_existed = user is None and conn.execute(
            "SELECT 1 FROM users WHERE username=?", (username,)
        ).fetchone() is None
    if user and not user["active"]:
        audit("login", False, request, username, data.get("client_id"), "account disabled")
        return HTMLResponse(
            account_page("帳號已停用", "<h1>帳號已停用</h1><p class='error'>此帳號已被停用，請洽詢系統管理者或您的主管協助恢復使用權限。</p><a class='button' href='/login'>返回登入</a>"),
            status_code=403,
        )
    lockout_since = utc_now() - LOGIN_LOCKOUT_WINDOW_SECONDS
    with db() as conn:
        recent_failures = conn.execute(
            "SELECT COUNT(*) AS n FROM audit_logs WHERE event=? AND username=? AND success=0 AND created_at>?",
            ("login", username, lockout_since),
        ).fetchone()["n"]
    if recent_failures >= LOGIN_LOCKOUT_MAX_ATTEMPTS:
        audit("login_blocked", False, request, username, data.get("client_id"), "too many recent failures")
        return HTMLResponse(
            account_page(
                "登入嘗試過多",
                f"<h1>登入嘗試過多</h1><p class='error'>此帳號的登入嘗試次數過多，請於 {LOGIN_LOCKOUT_WINDOW_SECONDS // 60} 分鐘後再試。</p><a class='button' href='/login'>返回登入</a>",
            ),
            status_code=429,
        )
    if not user or not verify_password(data["password"], user["password_hash"]):
        remaining_attempts = LOGIN_LOCKOUT_MAX_ATTEMPTS - recent_failures - 1
        if account_never_existed:
            audit("login", False, request, username, data.get("client_id"), "account not found")
            return HTMLResponse(
                account_page(
                    "查無此帳號",
                    "<h1>查無此帳號</h1><p class='error'>查無此帳號，請確認帳號／員工編號是否輸入正確；如尚未建立帳號，請洽詢系統管理者協助建立。</p><a class='button' href='/login'>返回登入</a>",
                ),
                status_code=401,
            )
        audit("login", False, request, username, data.get("client_id"), "invalid credentials")
        return HTMLResponse(
            account_page(
                "登入失敗",
                f"<h1>登入失敗</h1><p class='error'>帳號或密碼錯誤，還剩 {remaining_attempts} 次嘗試機會。</p><a class='button' href='/login'>返回登入</a>",
            ),
            status_code=401,
        )
    session_token = secrets.token_urlsafe(32)
    with db() as conn:
        if SINGLE_DEVICE_LOGIN:
            # 頂替掉這個帳號原本在其他裝置上的登入狀態——這裡下手，而不是
            # 事後用排程去清，才能保證「新裝置登入成功的那一刻」舊裝置就
            # 立刻失效，不會有兩個裝置同時有效的空窗期。標記 revoked_reason
            # 而不是直接刪掉整列，是為了讓被頂替的那個裝置（靠 /api/
            # session-check 輪詢，或下次操作時）能明確顯示「您已在其他
            # 裝置登入」，而不是含糊的「請重新登入」；user_from_session()
            # 已經會排除 revoked_reason 不是 NULL 的列，效果等同已登出。
            conn.execute(
                "UPDATE sessions SET revoked_reason='single_device_login' WHERE user_id=?",
                (user["id"],),
            )
        conn.execute(
            "INSERT INTO sessions(token_hash,user_id,expires_at,created_at,last_seen_at) VALUES(?,?,?,?,?)",
            (
                hashlib.sha256(session_token.encode()).hexdigest(),
                user["id"],
                utc_now() + SESSION_TTL,
                utc_now(),
                utc_now(),
            ),
        )
    if user["must_change_password"]:
        # 帶著初始密碼登入：先建立 session（讓使用者能進到修改密碼頁面），
        # 但不核發 portal 導向、也不核發 OAuth 授權碼——下游系統一律進不
        # 去，直到密碼變更完成為止。OAuth 登入的情況下，使用者變更完密碼
        # 會被登出、需要回到原本的系統重新點一次登入，才會再走一次這裡的
        # 授權流程（見 change_password()）。
        audit("login", True, request, user["username"], data.get("client_id"), detail="must change password")
        response = RedirectResponse("/security", status_code=303)
    elif portal_login:
        audit("login", True, request, user["username"], detail="central portal")
        response = RedirectResponse("/portal", status_code=303)
    elif not user_has_client_access(user["id"], data["client_id"]):
        audit("login", True, request, user["username"], data["client_id"])
        audit("authorize", False, request, user["username"], data["client_id"], "client access denied")
        response = client_access_forbidden(oauth_client)
    else:
        code = issue_code(
            user["id"], data["client_id"], data["redirect_uri"],
            data.get("scope", "openid profile roles"), data.get("nonce", ""), data["code_challenge"],
        )
        audit("login", True, request, user["username"], data["client_id"])
        response = redirect_with_code(data["redirect_uri"], code, data["state"])
    response.set_cookie(
        "iam_session",
        session_token,
        max_age=SESSION_TTL,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/oauth/token")
async def token(request: Request):
    data = await form_data(request)
    if data.get("grant_type") != "authorization_code":
        raise HTTPException(status_code=400, detail="Unsupported grant_type")
    client = get_client(data.get("client_id", ""))
    if not client:
        raise HTTPException(status_code=401, detail="Invalid client")
    supplied_hash = hashlib.sha256(data.get("client_secret", "").encode()).hexdigest()
    if not hmac.compare_digest(supplied_hash, client["client_secret_hash"]):
        raise HTTPException(status_code=401, detail="Invalid client")
    code_hash = hashlib.sha256(data.get("code", "").encode()).hexdigest()
    with db() as conn:
        code = conn.execute(
            """
            SELECT authorization_codes.*, users.username, users.display_name, users.legal_name,
                   users.department, users.job_title, users.avatar_filename,
                   users.email, users.active, users.deleted_at
            FROM authorization_codes JOIN users ON users.id=authorization_codes.user_id
            WHERE code_hash=?
            """,
            (code_hash,),
        ).fetchone()
        if (
            not code
            or code["used_at"]
            or code["expires_at"] <= utc_now()
            or not code["active"]
            or code["deleted_at"] is not None
            or code["client_id"] != data.get("client_id")
            or code["redirect_uri"] != data.get("redirect_uri")
        ):
            raise HTTPException(status_code=400, detail="Invalid authorization code")
        verifier_hash = b64url(hashlib.sha256(data.get("code_verifier", "").encode()).digest())
        if not hmac.compare_digest(verifier_hash, code["code_challenge"]):
            raise HTTPException(status_code=400, detail="Invalid PKCE verifier")
        # 上面的 SELECT 只是先做一次快速檢查；真正決定「這個 code 能不能用」的
        # 是這支 UPDATE 本身——WHERE 條件多加 used_at IS NULL，讓兩個並發請求
        # 用同一個 code 換 token 時，只有先取得那筆資料列鎖的一個能真的把
        # used_at 改成非 NULL，另一個 UPDATE 會因為條件不成立而 rowcount=0，
        # 藉此擋下重放，而不是靠前面 SELECT 當下看到的（可能已經過期的）快照。
        claim = conn.execute(
            "UPDATE authorization_codes SET used_at=? WHERE code_hash=? AND used_at IS NULL",
            (utc_now(), code_hash),
        )
        if claim.rowcount == 0:
            raise HTTPException(status_code=400, detail="Invalid authorization code")
        roles = [
            row["role"]
            for row in conn.execute(
                "SELECT role FROM user_roles WHERE user_id=? AND client_id=? ORDER BY role",
                (code["user_id"], code["client_id"]),
            )
        ]
    now = utc_now()
    common = {
        "iss": ISSUER,
        "sub": code["user_id"],
        "aud": code["client_id"],
        "iat": now,
        "exp": now + TOKEN_TTL,
        "username": code["username"],
        "name": code["display_name"],
        "legal_name": code["legal_name"],
        "department": code["department"],
        # 部門鏈（根→葉）：下游系統做「含下層部門」的授權比對用；沒有對應
        # 節點的部門名稱只會是 [自己]，等同組織樹功能上線前的行為。
        "department_path": department_path(code["department"]),
        "job_title": code["job_title"],
        "avatar_filename": code["avatar_filename"],
        # 員工公司信箱是所有已授權子系統的固定身分欄位。欄位始終
        # 存在；中央 IAM 尚未登記信箱時才回 null，不提供子系統個別關閉開關。
        "email": code["email"],
        "roles": roles,
        "scope": code["scope"],
    }
    if code["client_id"] in IAM_ADMIN_ONLY_CLIENTS:
        # 使用者在中央平台自己的角色；只核發給只開放給中央平台管理者的系統
        # （例如資料庫總覽），讓它自己再確認一次。其他系統不會拿到這個欄位。
        common["iam_roles"] = sorted(iam_roles_for(code["user_id"]))
    access_token = sign_jwt({**common, "token_use": "access"})
    id_token = sign_jwt({**common, "token_use": "id", "nonce": code["nonce"]})
    return {
        "access_token": access_token,
        "id_token": id_token,
        "token_type": "Bearer",
        "expires_in": TOKEN_TTL,
        "scope": code["scope"],
    }


def bearer_payload(request: Request):
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Bearer token required")
    return decode_jwt(authorization[7:])


@router.get("/userinfo")
def userinfo(request: Request):
    payload = bearer_payload(request)
    # iam_roles 只有 IAM_ADMIN_ONLY_CLIENTS 的 token 才有；沒有就完全不回這個欄位。
    extra = {"iam_roles": payload["iam_roles"]} if "iam_roles" in payload else {}
    return {
        **extra,
        "sub": payload["sub"],
        "preferred_username": payload["username"],
        "name": payload["name"],
        "legal_name": payload.get("legal_name") or payload["name"],
        "department": payload.get("department"),
        # 舊 token（部署前簽發）沒有這個欄位時退回只有自己這一層。
        "department_path": payload.get("department_path")
        or ([payload["department"]] if payload.get("department") else []),
        "job_title": payload.get("job_title"),
        "avatar_filename": payload.get("avatar_filename"),
        "email": payload.get("email"),
        "roles": payload.get("roles", []),
        "aud": payload["aud"],
    }


@router.get("/logout")
def logout(request: Request, post_logout_redirect_uri: str = "/login"):
    if not valid_post_logout_redirect(post_logout_redirect_uri):
        raise HTTPException(status_code=400, detail="Invalid post_logout_redirect_uri")
    token = request.cookies.get("iam_session")
    if token:
        with db() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
    response = RedirectResponse(post_logout_redirect_uri, status_code=303)
    # In local development all applications use the same host with different
    # ports. Browser cookies are scoped by host/path (not by port), so central
    # logout must clear every application's SSO cookie to avoid stale identities.
    for cookie_name in LOGOUT_COOKIE_NAMES:
        response.delete_cookie(cookie_name, path="/", secure=COOKIE_SECURE, samesite="lax")
    return response


def valid_post_logout_redirect(uri: str) -> bool:
    if uri.startswith("/") and not uri.startswith("//"):
        return True
    candidate = urlparse(uri)
    if candidate.scheme not in ("http", "https") or not candidate.netloc:
        return False
    candidate_hosts = {candidate.netloc}
    if candidate.netloc.startswith("127.0.0.1"):
        candidate_hosts.add(candidate.netloc.replace("127.0.0.1", "localhost", 1))
    elif candidate.netloc.startswith("localhost"):
        candidate_hosts.add(candidate.netloc.replace("localhost", "127.0.0.1", 1))
    with db() as conn:
        clients = conn.execute("SELECT redirect_uris FROM clients").fetchall()
    for client in clients:
        for redirect_uri in json.loads(client["redirect_uris"]):
            registered = urlparse(redirect_uri)
            if registered.scheme == candidate.scheme and registered.netloc in candidate_hosts:
                return True
    return False
