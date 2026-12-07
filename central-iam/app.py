from fastapi import FastAPI, Request

from iam.db import close_db_pool, init_db

from routes import (
    account_pages,
    admin_departments,
    admin_ops,
    admin_profiles,
    admin_users,
    auth_pages,
    calendar,
    client_directory,
    misc_api,
    notifications,
    oauth,
    pages,
    progress,
    static_assets,
)

app = FastAPI(title="Central IAM MVP", version="0.1.0")


@app.middleware("http")
async def no_store_cache_headers(request: Request, call_next):
    """避免瀏覽器把帳號、權限這類會頻繁變動的頁面存進上一頁/下一頁快取
    （bfcache）。沒有這個標頭時，管理者新增/移除權限後按瀏覽器上一頁，
    可能會看到操作前的舊畫面快照，誤以為剛剛的變更消失了——實際上資料庫
    內容是對的，只是畫面沒有重新跟伺服器要資料。"""
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.on_event("startup")
def startup():
    init_db()


@app.on_event("shutdown")
def shutdown():
    close_db_pool()


app.include_router(pages.router)
app.include_router(account_pages.router)
app.include_router(calendar.router)
app.include_router(admin_users.router)
app.include_router(admin_profiles.router)
app.include_router(admin_departments.router)
app.include_router(admin_ops.router)
app.include_router(misc_api.router)
app.include_router(client_directory.router)
app.include_router(notifications.router)
app.include_router(progress.router)
app.include_router(static_assets.router)
app.include_router(auth_pages.router)
app.include_router(oauth.router)
