from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException

from . import catalog, database, sources
from .session_auth import require_admin

# 整個 /api 都要求中央 IAM 管理員；沒有任何不需驗證的資料端點。
router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@router.get("/overview")
def overview():
    """平台（原本的內容，欄位不變）＋ extra_sources（其他資料來源，例如 CRM）。
    某個其他來源連不上時，只有那一塊回 available=false，不影響平台。"""
    subsystems = catalog.list_subsystems()
    return {
        "generated_at": _now(),
        "database": catalog.database_info(),
        "totals": {
            "subsystems": len(subsystems),
            "tables": sum(item["table_count"] for item in subsystems),
            "approx_rows": sum(item["approx_rows"] for item in subsystems),
            "total_bytes": sum(item["total_bytes"] for item in subsystems),
        },
        "subsystems": subsystems,
        "extra_sources": [catalog.source_overview(source.id) for source in sources.extra_sources()],
    }


@router.get("/subsystems/{schema}")
def subsystem(schema: str):
    detail = catalog.get_subsystem(schema)
    if detail is None:
        raise HTTPException(status_code=404, detail="找不到這個子系統")
    detail["generated_at"] = _now()
    return detail


@router.get("/sources/{source}/subsystems/{schema}")
def source_subsystem(source: str, schema: str):
    if sources.get(source) is None:
        raise HTTPException(status_code=404, detail="找不到這個資料來源")
    try:
        detail = catalog.get_subsystem(schema, source)
    except database.SourceUnavailableError:
        raise HTTPException(status_code=503, detail="目前無法連線到這個資料來源")
    if detail is None:
        raise HTTPException(status_code=404, detail="找不到這個子系統")
    detail["generated_at"] = _now()
    return detail


@router.get("/me")
def me(user: dict = Depends(require_admin)):
    return {"username": user.get("username", ""), "displayName": user.get("displayName", "")}
