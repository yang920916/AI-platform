from fastapi import APIRouter, Depends, HTTPException, Query

from . import files
from .database import LogUnavailableError
from .session_auth import require_admin
from .trends import RANGES

# 檔案型資料與備份狀態：整個 /api 都要求中央 IAM 管理員。只有資料夾的大小、檔案數與備份檔的時間與大小，
# 不含任何檔案的內容。統計讀不到時只有這一頁顯示「暫時無法讀取」。
router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


@router.get("/files")
def file_report(days: int = Query(30)):
    if days not in RANGES:
        raise HTTPException(status_code=400, detail="只支援近 30 天、90 天、一年")
    try:
        return files.report(days)
    except LogUnavailableError:
        raise HTTPException(status_code=503, detail="統計與異動紀錄暫時無法讀取")
