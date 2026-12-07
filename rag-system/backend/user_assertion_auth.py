"""Auth dependency for /v1/me/* (Phase 4: meeting-system proxying an
authenticated end user's query). Unlike session_auth.py's locally-signed
admin cookie, this verifies a Bearer token central-iam signed for a
different audience -- rag-system never holds IAM_SIGNING_SECRET, so
verification is always a server-to-server call back to central-iam's
POST /api/verify-user-assertion (central-iam/routes/misc_api.py), never a
local decode."""

import httpx
from fastapi import Depends, Header, HTTPException

from .auth import require_system_key
from .config import config
from .permissions import RAG_ADMIN


def verify_user_assertion(token: str) -> dict:
    """Any failure (connection error, timeout, non-200) is a flat 401 -- no
    local fallback verification path, matching §4.4's fail-closed posture:
    rag-system never trusts an identity claim it cannot confirm with
    central-iam itself."""
    try:
        response = httpx.post(
            f"{config.iam_internal_url}/api/verify-user-assertion",
            data={
                "client_id": config.oauth_client_id,
                "client_secret": config.oauth_client_secret,
                "assertion": token,
            },
            timeout=5,
        )
    except httpx.HTTPError:
        raise HTTPException(status_code=401, detail="無法驗證使用者身分（中央 IAM 無法連線）") from None
    if response.status_code != 200:
        raise HTTPException(status_code=401, detail="使用者身分驗證失敗或已過期")
    return response.json()


def require_user_assertion(
    authorization: str = Header(default=""), system: str = Depends(require_system_key),
) -> dict:
    """/v1/me/* 專用：X-System-Key（證明呼叫系統身分，沿用既有
    require_system_key）加上 Authorization: Bearer <assertion>（證明終端
    使用者身分），兩者缺一不可，對應企劃書§4.4判斷順序的前兩步。回傳的
    dict 鍵名刻意跟 session_auth.py 的既有慣例一致（subject_id/department/
    roles），讓 permissions.can_view/can_edit 直接重用，不用為這條新路徑
    另外寫一份判斷邏輯。

    不再要求使用者持有 rag 角色。誰能「透過某個系統查詢」由那個系統自己的
    角色決定（例如 meeting:user、客服機器人的角色），rag-system 這一層把關的是
    兩件事：呼叫系統有沒有被授權查這個知識庫（collection_clients），以及這位
    使用者依部門與個別授權看不看得到（permissions.can_view）。rag:user 只代表
    「可以登入 RAG 管理頁」，不是查詢的前提；沒有 rag 角色的人 roles 為空，
    絕不會取得管理者的旁路（can_view／can_edit 只認 rag:admin）。"""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少使用者身分憑證")
    claims = verify_user_assertion(authorization[7:])
    if claims.get("azp") != system:
        raise HTTPException(status_code=401, detail="使用者身分憑證的發出對象與呼叫系統不符")
    # 只保留 rag 自己的角色；其他系統的角色（meeting:user…）一律忽略
    roles = [role for role in claims.get("roles", []) if role in ("rag:user", RAG_ADMIN)]
    return {
        "subject_id": claims["sub"], "department": claims.get("department"),
        # central-iam 在驗證當下計算的部門鏈（根→葉）；舊版 IAM 沒有這個
        # 欄位時 department_chain() 會退回只有 department 自己。
        "department_path": claims.get("department_path") or [],
        "roles": roles, "client_system": system,
    }
