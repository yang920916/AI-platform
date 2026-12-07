from fastapi import APIRouter, Depends, HTTPException, Query

from . import catalog, rows, sources, view_log
from .config import config
from .database import LogUnavailableError, SourceUnavailableError
from .session_auth import require_admin

# 資料內容、檢視紀錄、遮罩清單：整個 /api 都要求中央 IAM 管理員。
router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])

LOG_UNAVAILABLE = "檢視紀錄暫時無法使用。為了不留下沒有紀錄的查看，暫時不提供資料內容。"


def _browse(source, schema, table, page, page_size, sort, desc, column, q, user):
    def write_log():
        view_log.record(
            user,
            schema=schema,
            table=table,
            page=page,
            page_size=page_size,
            sort=sort or None,
            desc=desc,
            column=column,
            q=(q or "").strip() or None,
        )

    try:
        return rows.browse(
            schema, table, page=page, page_size=page_size, sort=sort or None, desc=desc,
            column=column or None, q=q, before_query=write_log, source=source,
        )
    except rows.BrowseError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
    except LogUnavailableError:
        raise HTTPException(status_code=503, detail=LOG_UNAVAILABLE)
    except SourceUnavailableError:
        raise HTTPException(status_code=503, detail="目前無法連線到這個資料來源")


@router.get("/subsystems/{schema}/tables/{table}/rows")
def table_rows(
    schema: str,
    table: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(config.page_size_default, ge=1),
    sort: str | None = None,
    desc: bool = False,
    column: str | None = None,
    q: str | None = None,
    user: dict = Depends(require_admin),
):
    return _browse(sources.PLATFORM_ID, schema, table, page, page_size, sort, desc, column, q, user)


@router.get("/sources/{source}/subsystems/{schema}/tables/{table}/rows")
def source_table_rows(
    source: str,
    schema: str,
    table: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(config.page_size_default, ge=1),
    sort: str | None = None,
    desc: bool = False,
    column: str | None = None,
    q: str | None = None,
    user: dict = Depends(require_admin),
):
    """其他資料來源目前一律只看結構：這支會回 403（rows.browse 在讀任何東西、寫任何紀錄之前就拒絕）。"""
    return _browse(source, schema, table, page, page_size, sort, desc, column, q, user)


@router.get("/view-log")
def view_log_entries(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100), q: str | None = None):
    try:
        return view_log.list_entries(page=page, page_size=page_size, q=(q or "").strip()[: config.search_max_chars] or None)
    except LogUnavailableError:
        raise HTTPException(status_code=503, detail="檢視紀錄暫時無法讀取")


@router.get("/masking")
def masking_list():
    return catalog.masking_report()
