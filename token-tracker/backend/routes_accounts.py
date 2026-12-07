"""一般成員用的 API：連結自己的帳號、看自己的額度、設定自己的提醒。

只看得到「自己的」帳號：別人的帳號 id 一律回「找不到」，不透露它存不存在。"""

import time
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from . import accounts as account_store
from . import database, history
from .config import config
from .errors import ApiError
from .session_auth import is_admin, require_user
from .status import account_view

router = APIRouter(prefix="/api")


class CreateAccount(BaseModel):
    provider: Literal["codex", "claude"]
    display_name: str


class RenameAccount(BaseModel):
    display_name: str


class Preferences(BaseModel):
    alerts_enabled: bool


@router.get("/me")
def me(user: dict = Depends(require_user)):
    return {
        "username": user["username"],
        "name": user.get("displayName") or user["username"],
        "isAdmin": is_admin(user),
        "reportIntervalSeconds": config.report_interval_seconds,
        "refreshMinIntervalSeconds": config.refresh_min_interval_seconds,
        "alertThresholds": list(config.alert_thresholds),
        "contact": config.contact,
    }


@router.get("/accounts")
def list_accounts(user: dict = Depends(require_user)):
    now = time.time()
    name = user.get("displayName") or ""
    if name:
        database.fetch_all(  # 順手讓總覽上的姓名跟登入時的一致（沒有結果要回傳，只是執行）
            "UPDATE accounts SET owner_name = %s WHERE owner_username = %s AND owner_name <> %s RETURNING id",
            (name[:100], user["username"], name[:100]),
        )
    rows = account_store.list_for_owner(user["username"])
    return {"accounts": [account_view(row, now) for row in rows], "server_time": int(now)}


@router.post("/accounts", status_code=201)
def create_account(body: CreateAccount, user: dict = Depends(require_user)):
    row, token = account_store.create(user["username"], user.get("displayName") or "", body.provider, body.display_name)
    # 連結碼只在這一次回應裡出現，之後無法再查（資料庫只存雜湊）。
    return {"account": account_view(row, time.time()), "link_token": token}


@router.patch("/accounts/{account_id}")
def rename_account(account_id: uuid.UUID, body: RenameAccount, user: dict = Depends(require_user)):
    row = account_store.rename(account_id, user["username"], body.display_name)
    return {"account": account_view(row, time.time())}


@router.delete("/accounts/{account_id}")
def unlink_account(account_id: uuid.UUID, user: dict = Depends(require_user)):
    account_store.delete_owned(account_id, user["username"])
    return {"ok": True}


@router.post("/accounts/{account_id}/rotate")
def rotate_link(account_id: uuid.UUID, user: dict = Depends(require_user)):
    row, token = account_store.rotate_link_token(account_id, user["username"])
    return {"account": account_view(row, time.time()), "link_token": token}


@router.post("/accounts/{account_id}/refresh")
def refresh_account(account_id: uuid.UUID, user: dict = Depends(require_user)):
    account_store.request_refresh(account_id, user["username"])
    return {"ok": True, "message": "已通知回報程式，通常幾十秒內會更新。"}


@router.get("/accounts/{account_id}/history")
def account_history(account_id: uuid.UUID, days: int = Query(30, ge=1, le=366), user: dict = Depends(require_user)):
    """自己帳號的歷史：每日用量與各週期重設前的用量。別人的帳號一律回「找不到」。"""
    row = account_store.get_owned(account_id, user["username"])
    return {"account": {"id": str(row["id"]), "provider": row["provider"], "display_name": row["display_name"]}, **history.build_history(account_id, days)}


@router.get("/preferences")
def get_preferences(user: dict = Depends(require_user)):
    row = database.fetch_one("SELECT alerts_enabled FROM preferences WHERE username = %s", (user["username"],))
    return {"alerts_enabled": True if row is None else bool(row["alerts_enabled"])}


@router.put("/preferences")
def put_preferences(body: Preferences, user: dict = Depends(require_user)):
    database.fetch_all(
        """INSERT INTO preferences (username, alerts_enabled, updated_at) VALUES (%s, %s, now())
           ON CONFLICT (username) DO UPDATE SET alerts_enabled = EXCLUDED.alerts_enabled, updated_at = now() RETURNING username""",
        (user["username"], body.alerts_enabled),
    )
    return {"alerts_enabled": body.alerts_enabled}
