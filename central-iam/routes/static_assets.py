import re
from fastapi.responses import FileResponse
from fastapi import APIRouter, HTTPException, Request
from iam.config import AVATAR_DIR, STATIC_DIR
from iam.db import db
from iam.security import decode_jwt
from iam.session import user_from_session


router = APIRouter()


@router.get("/static/{filename}")
def static_asset(filename: str):
    # 公開的品牌資產（登入頁 Logo 等），不需要登入即可讀取——跟 /avatar 不同，
    # /avatar 是使用者個人大頭照，需要驗證身分才能看。檔名限制在白名單內，
    # 避免任意路徑讀取。
    if filename not in {
        "logo.png", "favicon.png", "databg.js", "theme.css", "theme.js",
        "assistant-widget.css", "assistant-widget.js",
        "easter-egg.png",
    }:
        raise HTTPException(status_code=404, detail="Not found")
    path = STATIC_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path)


def _owns_avatar_via_bearer_token(request: Request, filename: str) -> bool:
    # Lets a downstream subsystem's *backend* fetch a user's avatar bytes
    # server-to-server with the OAuth access token it already holds from
    # that user's login (e.g. right after calling /userinfo), without a
    # central-iam session cookie. Still strictly self-only: the token's own
    # `sub` must own this exact filename, same restriction as the cookie
    # path below.
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Bearer "):
        return False
    try:
        payload = decode_jwt(authorization[7:])
    except Exception:
        return False
    with db() as conn:
        row = conn.execute("SELECT avatar_filename FROM users WHERE id=?", (payload.get("sub"),)).fetchone()
    return bool(row and row["avatar_filename"] == filename)


@router.get("/avatar/{filename}")
def avatar(request: Request, filename: str):
    if not re.fullmatch(r"[0-9a-f-]+\.(jpg|png|webp)", filename):
        raise HTTPException(status_code=404, detail="Avatar not found")
    user = user_from_session(request)
    owns_via_session = bool(user) and "avatar_filename" in user.keys() and user["avatar_filename"] == filename
    if not owns_via_session and not _owns_avatar_via_bearer_token(request, filename):
        raise HTTPException(status_code=404, detail="Avatar not found")
    path = AVATAR_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Avatar not found")
    return FileResponse(path)
