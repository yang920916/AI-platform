import time
from typing import Optional

import jwt
from fastapi import Cookie, Depends, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.config import config
from backend.database import iam_db

security = HTTPBearer(auto_error=False)


def create_access_token(user: dict, central_marker: str | None = None) -> str:
    now = int(time.time())
    expires_at = now + config.session_hours * 3600
    session_id = iam_db.create_session(user["id"], expires_at, central_marker)
    payload = {
        "sub": user["id"],
        "username": user["username"],
        "role": user["role"],
        "jti": session_id,
        "iat": now,
        "exp": expires_at,
    }
    return jwt.encode(payload, config.jwt_secret, algorithm=config.jwt_algorithm)


def decode_token(token: str) -> dict:
    if not config.jwt_secret:
        raise HTTPException(status_code=503, detail="伺服器尚未設定 JWT_SECRET")
    try:
        return jwt.decode(token, config.jwt_secret, algorithms=[config.jwt_algorithm])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="登入已過期，請重新登入")
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="登入憑證無效")


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Security(security),
    session_token: Optional[str] = Cookie(default=None, alias="pii_session"),
):
    jwt_token = credentials.credentials if credentials else session_token
    if not jwt_token:
        raise HTTPException(status_code=401, detail="請先登入")
    payload = decode_token(jwt_token)
    user = iam_db.get_app_user_by_id(payload.get("sub", ""))
    if not user or not user["is_active"]:
        raise HTTPException(status_code=401, detail="帳號不存在或已停用")
    if not iam_db.valid_session(payload.get("jti", ""), user["id"], int(time.time())):
        raise HTTPException(status_code=401, detail="登入工作階段已失效")
    return {
        "id": user["id"], "subject": user["subject"], "username": user["username"],
        "display_name": user["display_name"], "role": user["role"],
        "is_active": bool(user["is_active"]), "session_id": payload["jti"],
    }


def require_admin(current_user: dict = Depends(get_current_user)):
    if current_user["role"] != "admin":
        raise HTTPException(status_code=403, detail="此功能僅限管理者")
    return current_user
