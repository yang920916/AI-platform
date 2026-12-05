import hashlib
import hmac
import json
import secrets
from urllib.parse import urlencode
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from iam.config import (
    ASSISTANT_PUBLIC_PORT,
    CRM_PUBLIC_PORT,
    DOWNSTREAM_SYSTEM_LABELS,
    EDUTRACK_PUBLIC_PORT,
    IAM_CLIENT_ID,
    MEETING_PUBLIC_PORT,
    MK_DASHBOARD_PUBLIC_PORT,
    TODO_PUBLIC_PORT,
    TOKEN_TRACKER_PUBLIC_PORT,
    PII_PUBLIC_PORT,
    REQUEST_PORTAL_PUBLIC_PORT,
)
from iam.gateway_client import cross_system_url
from iam.db import db
from iam.security import utc_now


def get_client(client_id: str):
    with db() as conn:
        return conn.execute("SELECT * FROM clients WHERE client_id=?", (client_id,)).fetchone()


def authenticate_api_client(client_id: str, client_secret: str):
    """驗證伺服器對伺服器呼叫使用的既有 OAuth client 憑證。

    通知、排隊序號與 session marker 都建立在同一組 client_id／secret 信任
    基礎上；這個 helper 先提供給通知 API 使用，避免通知來源只是 request body
    裡一個可以任意冒用的文字欄位。
    """
    client = get_client(client_id)
    supplied_hash = hashlib.sha256(client_secret.encode()).hexdigest()
    if not client or not hmac.compare_digest(supplied_hash, client["client_secret_hash"]):
        raise HTTPException(status_code=401, detail="Invalid client credentials")
    return client


def notification_target_path_is_safe(path: str) -> bool:
    """通知只能連到來源系統自己的相對路徑，不接受任意外部網址。"""
    return bool(
        path
        and path.startswith("/")
        and not path.startswith("//")
        and "\\" not in path
        and "\r" not in path
        and "\n" not in path
    )


def notification_target_url(request: Request, source_client_id: str, target_path: str | None) -> str | None:
    if not target_path or not notification_target_path_is_safe(target_path):
        return None
    if source_client_id == IAM_CLIENT_ID:
        return target_path
    if source_client_id == "meeting-system":
        return cross_system_url(request, MEETING_PUBLIC_PORT, target_path)
    if source_client_id == "pii-system":
        return cross_system_url(request, PII_PUBLIC_PORT, target_path)
    if source_client_id == "edutrack":
        return cross_system_url(request, EDUTRACK_PUBLIC_PORT, target_path)
    if source_client_id == "internal-request-portal":
        return cross_system_url(request, REQUEST_PORTAL_PUBLIC_PORT, target_path)
    if source_client_id == "mk-dashboard":
        return cross_system_url(request, MK_DASHBOARD_PUBLIC_PORT, target_path)
    if source_client_id == "todo":
        return cross_system_url(request, TODO_PUBLIC_PORT, target_path)
    if source_client_id == "token-tracker":
        return cross_system_url(request, TOKEN_TRACKER_PUBLIC_PORT, target_path)
    if source_client_id == "assistant":
        return cross_system_url(request, ASSISTANT_PUBLIC_PORT, target_path)
    if source_client_id == "crm":
        return cross_system_url(request, CRM_PUBLIC_PORT, target_path)
    # 尚未設定公開入口對應的新系統仍可送文字與操作通知，只是不產生會把
    # 使用者導向未知主機的連結；之後新增系統時再於此明確加入映射。
    return None


def notification_source_label(client_id: str, registered_name: str) -> str:
    if client_id == IAM_CLIENT_ID:
        return "AI 工具間"
    return DOWNSTREAM_SYSTEM_LABELS.get(client_id, registered_name or client_id)


def _loopback_variants(uri: str) -> set[str]:
    variants = {uri}
    if "://127.0.0.1" in uri:
        variants.add(uri.replace("://127.0.0.1", "://localhost"))
    elif "://localhost" in uri:
        variants.add(uri.replace("://localhost", "://127.0.0.1"))
    return variants


def validate_authorize_params(client_id: str, redirect_uri: str, code_challenge: str):
    client = get_client(client_id)
    if not client:
        raise HTTPException(status_code=400, detail="Unknown client")
    allowed_uris = set(json.loads(client["redirect_uris"]))
    all_allowed = set()
    for u in allowed_uris:
        all_allowed.update(_loopback_variants(u))
    if redirect_uri not in all_allowed:
        raise HTTPException(status_code=400, detail="Invalid redirect_uri")
    if not code_challenge:
        raise HTTPException(status_code=400, detail="PKCE code_challenge is required")
    return client


def issue_code(user_id, client_id, redirect_uri, scope, nonce, code_challenge):
    code = secrets.token_urlsafe(32)
    with db() as conn:
        conn.execute(
            """
            INSERT INTO authorization_codes
            (code_hash,user_id,client_id,redirect_uri,scope,nonce,code_challenge,expires_at)
            VALUES(?,?,?,?,?,?,?,?)
            """,
            (
                hashlib.sha256(code.encode()).hexdigest(),
                user_id,
                client_id,
                redirect_uri,
                scope,
                nonce,
                code_challenge,
                utc_now() + 120,
            ),
        )
    return code


def redirect_with_code(redirect_uri, code, state):
    separator = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(f"{redirect_uri}{separator}{urlencode({'code': code, 'state': state})}", status_code=303)
