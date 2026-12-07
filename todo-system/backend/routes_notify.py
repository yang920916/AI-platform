"""個人的通知與頭像 API：每個登入的人（TODO:user 與 TODO:admin）都可以用。

範圍永遠是 session 裡的本人——沒有任何參數能指定別的帳號；通知依「本人現在看不看得到那個看板」過濾
（見 notifications.py）。標成已讀只影響本人的通知，不會改動看板的修訂號，也不寫進任何卡片的活動紀錄。
"""

from fastapi import APIRouter, Depends, Response

from . import iam_directory, notifications, schemas
from .errors import ApiError
from .session_auth import is_admin, require_user

router = APIRouter(prefix="/api")


@router.get("/notifications")
def list_notifications(user: dict = Depends(require_user)):
    result = notifications.list_for(user["username"], is_admin(user))
    result["avatars"] = iam_directory.avatar_versions({item["actorUsername"] for item in result["items"]})
    return result


@router.post("/notifications/read")
def mark_notifications_read(body: schemas.NotificationsRead, user: dict = Depends(require_user)):
    if not body.all and not body.ids:
        raise ApiError("請指定要標成已讀的通知", 422)
    return {"unread": notifications.mark_read(user["username"], is_admin(user), None if body.all else body.ids)}


@router.get("/avatar/{username}")
def avatar(username: str, _user: dict = Depends(require_user)):
    """中央 IAM 上的大頭照（本系統代為向中央 IAM 取得並快取）；沒有就是 404，畫面退回姓名縮寫。
    網址帶版本（?v=），更換照片後版本改變，瀏覽器就會重新取得。"""
    image = iam_directory.avatar_image(username)
    if not image:
        raise ApiError("沒有這個人的大頭照", 404)
    return Response(image[0], media_type=image[1], headers={"Cache-Control": "private, max-age=86400"})
