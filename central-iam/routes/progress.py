from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from iam.config import TODO_PUBLIC_PORT
from iam.gateway_client import cross_system_url


router = APIRouter()


@router.get("/progress")
@router.get("/admin/progress")
def progress_redirect(request: Request):
    """舊的「施工進度」公開頁與後台管理頁已經改版成管理部 TODO（todo-system）。

    首頁與 /portal「SOS 求救站」的卡片，以及舊的書籤，都還是連到這裡；一律導去 管理部 TODO 的登入入口
    （主機名稱沿用使用者這次連進來的網址，Session Cookie 才不會對不上）。需要登入、
    並且有 TODO:user（檢視）或 TODO:admin（管理部）才進得去，沒有權限的人會看到「權限不足」。
    舊的施工進度資料表（iam.progress_updates）沒有刪除，已由 todo-system 的 migration 0002 搬進看板。"""
    return RedirectResponse(cross_system_url(request, TODO_PUBLIC_PORT, "/login"), status_code=303)
