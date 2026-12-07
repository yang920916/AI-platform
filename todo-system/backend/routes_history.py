"""歷史紀錄 API：只有管理部（TODO:admin）看得到。一般同仁（TODO:user）連歷史存在與否都不該知道，
所以整組路由都要 TODO:admin，權限在每支 API 的依賴裡檢查，不靠畫面藏按鈕。

歷史本身只增不改：這裡只有讀取，沒有任何寫入或刪除的路由（資料庫層也沒有這個權限）。
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from . import history_queries, iam_directory
from .session_auth import require_admin

router = APIRouter(prefix="/api/history")

DATE = r"^\d{4}-\d{2}-\d{2}$"


def _filters(
    date_from: str | None = Query(None, alias="from", pattern=DATE),
    date_to: str | None = Query(None, alias="to", pattern=DATE),
    actor: str | None = Query(None, max_length=100),
    board_id: int | None = Query(None, alias="boardId"),
    card_id: int | None = Query(None, alias="cardId"),
    group: str | None = Query(None, max_length=20),
    action: str | None = Query(None, max_length=40),
    source: str | None = Query(None, max_length=10),
    q: str | None = Query(None, max_length=history_queries.MAX_KEYWORD),
) -> history_queries.Filters:
    return history_queries.Filters(
        date_from=date_from, date_to=date_to, actor=(actor or None), board_id=board_id, card_id=card_id,
        group=(group or None), action=(action or None), source=(source or None), q=((q or "").strip() or None),
    ).validate()


@router.get("/meta")
def meta(_admin: dict = Depends(require_admin)):
    """篩選用的選項（成員、看板、操作類型）與紀錄涵蓋的期間。"""
    return history_queries.meta()


@router.get("")
def list_history(
    limit: int = Query(50, ge=1, le=history_queries.MAX_PAGE),
    before: int | None = Query(None, ge=1),
    filters: history_queries.Filters = Depends(_filters),
    _admin: dict = Depends(require_admin),
):
    """時間軸，由新到舊；before 是上一頁最後一筆的 id（往更早的翻）。"""
    result = history_queries.search(filters, limit, before)
    # 這一頁用得到的大頭照版本（中央 IAM 連不上時是空的，畫面退回姓名縮寫；iam_directory 不會丟錯）。
    result["avatars"] = iam_directory.avatar_versions({event["actorUsername"] for event in result["events"]})
    return result


@router.get("/stats")
def history_stats(filters: history_queries.Filters = Depends(_filters), _admin: dict = Depends(require_admin)):
    return history_queries.stats(filters)


@router.get("/export")
def export_history(filters: history_queries.Filters = Depends(_filters), _admin: dict = Depends(require_admin)):
    """目前篩選結果匯出成 CSV。"""
    name = datetime.now().strftime("todo-history-%Y%m%d.csv")
    return StreamingResponse(
        history_queries.export_csv(filters),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
