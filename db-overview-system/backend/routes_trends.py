from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query

from . import changes, snapshots, trends
from .database import LogUnavailableError
from .session_auth import require_admin

# 成長趨勢與結構異動：整個 /api 都要求中央 IAM 管理員。資料來自總覽自己的紀錄表（走紀錄帳號），
# 讀不到時只有這幾頁顯示「暫時無法讀取」，結構頁與資料內容不受影響。
router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])

UNAVAILABLE = "統計與異動紀錄暫時無法讀取"


def _days(days: int) -> int:
    if days not in trends.RANGES:
        raise HTTPException(status_code=400, detail="只支援近 30 天、90 天、一年")
    return days


@router.get("/trends")
def trend_report(days: int = Query(30)):
    try:
        return trends.report(_days(days))
    except LogUnavailableError:
        raise HTTPException(status_code=503, detail=UNAVAILABLE)


@router.get("/trends/table")
def table_trend(source: str, schema: str, table: str, days: int = Query(30)):
    try:
        data = trends.table_series(source, schema, table, trends.today() - timedelta(days=_days(days)))
    except LogUnavailableError:
        raise HTTPException(status_code=503, detail=UNAVAILABLE)
    return {"source": source, "schema": schema, "table": table, "days": days, **data}


@router.get("/growth")
def growth(days: int = Query(30)):
    """首頁卡片上「近 30 天」的小標示。獨立一支 API：統計讀不到時，首頁只是少了這個標示，不受影響。"""
    try:
        return {"days": days, "sources": trends.growth_by_schema(_days(days))}
    except LogUnavailableError:
        raise HTTPException(status_code=503, detail=UNAVAILABLE)


@router.get("/schema-changes")
def schema_changes(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50)):
    try:
        listing = changes.list_batches(page=page, page_size=page_size)
        return {**listing, "baselines": changes.baselines(), "recording": snapshots.status()}
    except LogUnavailableError:
        raise HTTPException(status_code=503, detail=UNAVAILABLE)
