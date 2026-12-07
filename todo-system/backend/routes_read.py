"""唯讀 API：任何有 TODO:user 或 TODO:admin 的人都可以呼叫。"""

from fastapi import APIRouter, Depends

from . import backgrounds, iam_directory, notifications, theme_sync
from .config import config
from .schemas import REACTION_EMOJIS
from .session_auth import is_admin, require_admin, require_user
from .tx import current_revision
from .views import board_payload, card_payload

router = APIRouter(prefix="/api")


@router.get("/me")
def me(user: dict = Depends(require_user)):
    return {
        "username": user["username"],
        "name": user.get("displayName") or user["username"],
        "role": "admin" if is_admin(user) else "user",
        "canEdit": is_admin(user),
        "requestPortalPort": config.request_portal_public_port,
        "requestSyncEnabled": config.request_sync_active,
        "reactionEmojis": list(REACTION_EMOJIS),
        # 自己的大頭照：每個頁面打開都要問 /api/me，連第一次也不等中央 IAM（沒有快取就先沒有頭像，背景取得後下一個頁面就有了）。
        "avatars": iam_directory.avatar_versions([user["username"]], wait=False),
        # 使用者在中央平台選的主題（查不到就是 null，前端用本機設定）。
        "theme": theme_sync.user_theme(user.get("subject_id", "")),
        # 這個人自己設定的畫面背景（只影響本人）。
        "background": backgrounds.load(user["username"]),
    }


@router.get("/board")
def board(boardId: int | None = None, user: dict = Depends(require_user)):
    """看板內容；沒給 boardId 就是第一個看得到的看板。回應的 boards 是所有看得到的看板（切換列用）。"""
    return board_payload(boardId, is_admin(user))


@router.get("/board/revision")
def revision(user: dict = Depends(require_user)):
    # 順便帶這個人的未讀通知數：畫面每 15 秒問一次修訂號，不用另外再輪詢通知。
    return {"revision": current_revision(), "unread": notifications.unread_count(user["username"], is_admin(user))}


@router.get("/cards/{card_id}")
def card(card_id: int, user: dict = Depends(require_user)):
    return card_payload(card_id, is_admin(user))


@router.get("/directory")
def directory(_admin: dict = Depends(require_admin)):
    """替卡片挑選成員用的人員清單（中央 IAM 裡在本系統有角色的帳號）。"""
    return {"users": iam_directory.list_directory()}
