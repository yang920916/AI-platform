"""管理者用的 API：全公司額度總覽、停用他人的連結、稽核紀錄。

管理者看得到的只有額度數字與帳號基本資料——本系統本來就沒有憑證、對話內容或 token 明細（企劃書 3.3）。"""

import time
import uuid

from fastapi import APIRouter, Depends, Query

from . import accounts as account_store
from . import audit_log, history
from .errors import ApiError
from .session_auth import require_admin
from .status import account_view

router = APIRouter(prefix="/api/admin")

STATUSES = {"live", "stale", "unavailable", "pending"}


def _sort_key(view: dict):
    remaining = view["min_remaining_percent"]
    # 剩餘最少的排最前面；沒有數字的（等待回報、無法取得）排最後，再依成員與名稱穩定排序。
    return (remaining is None, remaining if remaining is not None else 0, view["owner_username"], view["display_name"])


@router.get("/accounts")
def overview(
    provider: str = Query("", max_length=10),
    status: str = Query("", max_length=20),
    q: str = Query("", max_length=60),
    _admin: dict = Depends(require_admin),
):
    now = time.time()
    views = [account_view(row, now) for row in account_store.list_all()]
    summary = {"total": len(views), **{name: sum(1 for v in views if v["status"] == name) for name in STATUSES}}
    needle = q.strip().lower()
    result = [
        v for v in views
        if (not provider or v["provider"] == provider)
        and (not status or v["status"] == status)
        and (not needle or needle in v["owner_username"].lower() or needle in v["owner_name"].lower() or needle in v["display_name"].lower())
    ]
    result.sort(key=_sort_key)
    return {"accounts": result, "summary": summary, "server_time": int(now)}


@router.get("/accounts/{account_id}/history")
def account_history(account_id: uuid.UUID, days: int = Query(30, ge=1, le=366), _admin: dict = Depends(require_admin)):
    """管理者查看任一帳號的歷史（管理者本來就看得到這些帳號的額度數字）。"""
    row = account_store.get(account_id)
    if row is None:
        raise ApiError("找不到這個帳號", 404)
    return {"account": {"id": str(row["id"]), "provider": row["provider"], "display_name": row["display_name"], "owner_username": row["owner_username"], "owner_name": row.get("owner_name") or ""},
            **history.build_history(account_id, days)}


@router.delete("/accounts/{account_id}")
def disable_account(account_id: uuid.UUID, reason: str = Query("", max_length=100), admin: dict = Depends(require_admin)):
    """停用（刪除）某個連結：額度資料一併刪除，並留下紀錄。成員之後可以重新連結。"""
    account_store.delete_by_admin(account_id, admin["username"], reason.strip())
    return {"ok": True}


@router.get("/audit")
def audit(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), _admin: dict = Depends(require_admin)):
    return audit_log.list_entries(limit, offset)
