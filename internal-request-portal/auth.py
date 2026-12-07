from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookies import SimpleCookie


CLIENT_ID = os.getenv("REQUEST_PORTAL_CLIENT_ID", "internal-request-portal")
CLIENT_SECRET = os.getenv("REQUEST_PORTAL_CLIENT_SECRET", "request-portal-client-dev-secret")
GATEWAY_SECRET = os.getenv(
    "REQUEST_PORTAL_GATEWAY_SECRET", "dev-only-change-this-request-portal-secret"
)
IAM_INTERNAL_URL = os.getenv("IAM_INTERNAL_URL", "http://central-iam:8000").rstrip("/")
IAM_PUBLIC_PORT = os.getenv("PLATFORM_IAM_PUBLIC_PORT", "8000")
SESSION_HOURS = max(1, int(os.getenv("SESSION_HOURS", "8")))
SECURE_COOKIE = os.getenv("SECURE_COOKIE", "false").lower() == "true"

SESSION_COOKIE_NAME = "request_portal_session"
STATE_COOKIE_NAME = "request_portal_oauth_state"
USER_ROLE = "request:user"
ADMIN_ROLE = "request:admin"


class AuthenticationError(Exception):
    pass


def ensure_configured() -> None:
    if not CLIENT_SECRET:
        raise AuthenticationError("需求提報系統尚未設定 OAuth client secret")
    if GATEWAY_SECRET.startswith("replace-with") or len(GATEWAY_SECRET.encode()) < 32:
        raise AuthenticationError("需求提報系統的 session 簽章密鑰必須至少 32 bytes")


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def sign_data(payload: dict) -> str:
    encoded = b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    signature = hmac.new(GATEWAY_SECRET.encode(), encoded.encode(), hashlib.sha256).digest()
    return f"{encoded}.{b64url(signature)}"


def verify_data(value: str) -> dict | None:
    if not value:
        return None
    try:
        encoded, signature = value.split(".", 1)
        expected = hmac.new(GATEWAY_SECRET.encode(), encoded.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, b64url_decode(signature)):
            return None
        payload = json.loads(b64url_decode(encoded))
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        return payload
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def _cookie_value(headers, name: str) -> str:
    cookie = SimpleCookie()
    cookie.load(headers.get("Cookie", ""))
    morsel = cookie.get(name)
    return morsel.value if morsel else ""


def current_user(headers) -> dict | None:
    return verify_data(_cookie_value(headers, SESSION_COOKIE_NAME))


def is_admin(user: dict | None) -> bool:
    return bool(user and ADMIN_ROLE in user.get("roles", []))


def has_access(user: dict | None) -> bool:
    roles = set(user.get("roles", [])) if user else set()
    return bool(roles & {USER_ROLE, ADMIN_ROLE})


def cookie_header(name: str, value: str, max_age: int) -> str:
    cookie = SimpleCookie()
    cookie[name] = value
    cookie[name]["path"] = "/"
    cookie[name]["max-age"] = str(max_age)
    cookie[name]["httponly"] = True
    cookie[name]["samesite"] = "Lax"
    if SECURE_COOKIE:
        cookie[name]["secure"] = True
    return cookie.output(header="").strip()


def delete_cookie_header(name: str) -> str:
    return cookie_header(name, "", 0)


def _request_scheme(headers) -> str:
    forwarded = headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip().lower()
    return forwarded if forwarded in ("http", "https") else "http"


def _request_host(headers) -> str:
    host = headers.get("Host", "127.0.0.1").strip()
    return host or "127.0.0.1"


def _request_hostname(headers) -> str:
    parsed = urllib.parse.urlsplit(f"//{_request_host(headers)}")
    return parsed.hostname or "127.0.0.1"


def own_origin(headers) -> str:
    return f"{_request_scheme(headers)}://{_request_host(headers)}"


def iam_public_origin(headers) -> str:
    return f"{_request_scheme(headers)}://{_request_hostname(headers)}:{IAM_PUBLIC_PORT}"


def callback_url(headers) -> str:
    return f"{own_origin(headers)}/auth/callback"


def safe_return_to(value: str) -> str:
    value = str(value or "").strip()
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or "\r" in value
        or "\n" in value
    ):
        return "/"
    return value


def start_login(headers, return_to: str = "/") -> tuple[str, str]:
    ensure_configured()
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    state_cookie = sign_data(
        {
            "state": state,
            "verifier": verifier,
            "return_to": safe_return_to(return_to),
            "exp": int(time.time()) + 300,
        }
    )
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": callback_url(headers),
        "response_type": "code",
        "scope": "openid profile roles",
        "state": state,
        "nonce": secrets.token_urlsafe(18),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    url = f"{iam_public_origin(headers)}/authorize?{urllib.parse.urlencode(params)}"
    return url, cookie_header(STATE_COOKIE_NAME, state_cookie, 300)


def _request_json(request: urllib.request.Request, timeout: int = 10) -> dict:
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise AuthenticationError("中央 IAM 暫時無法完成登入，請稍後再試") from exc


def finish_login(headers, query: dict[str, list[str]]) -> tuple[dict, str, str]:
    ensure_configured()
    stored = verify_data(_cookie_value(headers, STATE_COOKIE_NAME))
    code = (query.get("code") or [""])[0]
    state = (query.get("state") or [""])[0]
    if not stored or not code or not hmac.compare_digest(stored.get("state", ""), state):
        raise AuthenticationError("登入交易無效或已過期，請重新登入")

    token_body = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "redirect_uri": callback_url(headers),
            "code": code,
            "code_verifier": stored["verifier"],
        }
    ).encode()
    token = _request_json(
        urllib.request.Request(
            f"{IAM_INTERNAL_URL}/oauth/token",
            data=token_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    )
    access_token = token.get("access_token", "")
    if not access_token:
        raise AuthenticationError("中央 IAM 未回傳有效登入憑證")
    profile = _request_json(
        urllib.request.Request(
            f"{IAM_INTERNAL_URL}/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
    )
    if not has_access(profile):
        raise AuthenticationError("您的中央帳號尚未取得需求提報系統權限")

    session = {
        "sub": profile.get("sub", ""),
        "username": str(profile.get("preferred_username", "")).strip().upper(),
        # IAM 的 name 是使用者可自行修改的暱稱；提出人要顯示本名 legal_name
        "name": profile.get("legal_name") or profile.get("name") or profile.get("preferred_username") or "",
        "department": profile.get("department") or "",
        "email": profile.get("email") or "",
        "roles": profile.get("roles", []),
        "exp": int(time.time()) + SESSION_HOURS * 3600,
    }
    if not session["username"]:
        raise AuthenticationError("中央 IAM 未回傳有效帳號")
    return (
        session,
        cookie_header(SESSION_COOKIE_NAME, sign_data(session), SESSION_HOURS * 3600),
        safe_return_to(stored.get("return_to", "/")),
    )


def logout_url(headers) -> str:
    return_to = f"{own_origin(headers)}/logged-out"
    return f"{iam_public_origin(headers)}/logout?{urllib.parse.urlencode({'post_logout_redirect_uri': return_to})}"
