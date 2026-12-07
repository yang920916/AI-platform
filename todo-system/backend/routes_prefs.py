"""個人偏好：每個登入的人（TODO:user 與 TODO:admin）都可以設定自己的畫面背景。

這是「個人的顯示偏好」，不是看板資料：只影響本人的畫面，所以不受「只有 TODO:admin 能修改」的限制，
也不會改動看板的修訂號、不寫進任何卡片的活動紀錄。範圍永遠是 session 裡的本人，API 沒有任何參數能指定別的帳號。
"""

from fastapi import APIRouter, Depends, Request, Response

from . import backgrounds
from .errors import ApiError
from .schemas import BackgroundSettings
from .session_auth import require_user

router = APIRouter(prefix="/api/preferences")


@router.get("/background")
def get_background(user: dict = Depends(require_user)):
    return backgrounds.load(user["username"])


@router.put("/background")
def put_background(body: BackgroundSettings, user: dict = Depends(require_user)):
    return backgrounds.save_settings(user["username"], body)


@router.post("/background/image", status_code=201)
async def upload_background_image(request: Request, user: dict = Depends(require_user)):
    """圖片內容就是請求本文（原始位元組）；瀏覽器上傳前已經縮小壓縮。類型由伺服器看檔案內容判斷。"""
    return backgrounds.save_image(user["username"], await request.body())


@router.delete("/background/image")
def delete_background_image(user: dict = Depends(require_user)):
    return backgrounds.delete_image(user["username"])


@router.get("/background/image")
def get_background_image(request: Request, user: dict = Depends(require_user)):
    """只回傳「本人」的圖片（別人拿不到）；用 ETag 讓瀏覽器每次只需確認版本，換圖後立刻看到新的。"""
    found = backgrounds.load_image(user["username"])
    if found is None:
        raise ApiError("你還沒有上傳背景圖片", 404)
    content, content_type, version = found
    etag = f'"bg-{version}"'
    headers = {
        "ETag": etag,
        "Cache-Control": "private, no-cache",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content, media_type=content_type, headers=headers)
