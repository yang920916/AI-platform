from fastapi import APIRouter, HTTPException

from .database import fetch_all

router = APIRouter()


@router.get("/livez")
def livez():
    return {"status": "ok"}


@router.get("/health")
def health():
    """compose healthcheck 用：確認能連上資料庫。不需登入，也不回傳任何額度或帳號資料。"""
    try:
        fetch_all("SELECT 1 AS ok")
    except Exception:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ok"}
