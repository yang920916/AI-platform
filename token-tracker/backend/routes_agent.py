"""使用者電腦上回報程式用的 API。

驗證方式是「連結碼」（Authorization: Bearer tt_…），不是網站的登入 cookie：回報程式只能送出
這一個帳號的額度數字、問「要不要現在回報」，其他什麼都做不到。連結碼被更換或帳號被斷開／停用，
下一次呼叫就會得到 401。
"""

import os

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from . import accounts as account_store
from . import database, reports
from .config import config
from .errors import ApiError

router = APIRouter()

AGENT_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "agent", "token_tracker_agent.py")


def agent_account(request: Request) -> dict:
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    account = account_store.find_by_link_token(token) if token else None
    if account is None:
        raise ApiError("連結碼無效，或這個連結已被更換、斷開或停用。請回到網頁重新取得連結碼。", 401)
    return account


@router.post("/api/agent/report")
def agent_report(report: reports.Report, request: Request):
    account = agent_account(request)
    return reports.record_report(str(account["id"]), report)


@router.get("/api/agent/poll")
def agent_poll(request: Request):
    """回報程式在兩次回報之間輕輕問一下：成員有沒有按「立即更新」。"""
    account = agent_account(request)
    row = database.fetch_one(
        "SELECT a.refresh_requested_at, s.reported_at FROM accounts a LEFT JOIN snapshots s ON s.account_id = a.id WHERE a.id = %s",
        (str(account["id"]),),
    )
    requested = row and row["refresh_requested_at"]
    refresh = bool(requested and (row["reported_at"] is None or requested > row["reported_at"]))
    return {"refresh": refresh, "interval": config.report_interval_seconds}


@router.get("/agent/token_tracker_agent.py")
def download_agent():
    """回報程式本身（開放原始碼的單一檔案，不含任何機密或資料，所以不需登入就能下載）。"""
    if not os.path.exists(AGENT_FILE):
        raise ApiError("回報程式檔案不存在", 404)
    return FileResponse(AGENT_FILE, media_type="text/x-python; charset=utf-8", filename="token_tracker_agent.py")
