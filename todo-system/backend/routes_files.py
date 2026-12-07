"""附件：管理部上傳／刪除；有權限的人可以檢視與下載。需求提報系統的附件由本系統代為下載。"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

from . import plan_sync
from .changes import attachments
from .changes.attachments import clean_filename, inline_type_for
from .config import config
from .database import cursor, transaction
from .errors import ApiError
from .request_sync import client as sync_client
from .request_sync.client import SyncError
from .session_auth import is_admin, require_admin, require_user
from .tx import actor_from_session, write_tx
from .views import can_see_request_details, card_payload

router = APIRouter(prefix="/api")


def _file_headers(filename: str, inline_type: str | None, force_download: bool) -> dict:
    inline = inline_type is not None and not force_download
    headers = {
        "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(filename)}",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if inline and inline_type != "application/pdf":
        # PDF 以外直接顯示的類型加上 sandbox，檔案內容不能在本系統網域執行任何腳本。
        # （sandbox 會讓瀏覽器內建的 PDF 檢視器無法載入，所以 PDF 不加。）
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return headers


@router.post("/cards/{card_id}/attachments", status_code=201)
async def upload_attachment(card_id: int, request: Request, name: str = "", user: dict = Depends(require_admin)):
    """附件內容就是請求本文（原始位元組），檔名放在查詢參數 name：不需要額外的 multipart 套件。"""
    filename = clean_filename(name)
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > config.max_upload_bytes:
        raise ApiError(f"檔案太大，單一附件上限 {config.max_upload_bytes // (1024 * 1024)} MB", 413)
    content = await request.body()
    if len(content) > config.max_upload_bytes:
        raise ApiError(f"檔案太大，單一附件上限 {config.max_upload_bytes // (1024 * 1024)} MB", 413)
    actor = actor_from_session(user)
    with write_tx() as cur:
        attachment_id = attachments.add_attachment(cur, actor, card_id, filename, content)
    # 企劃書：附件檔名有「企劃書」「企劃案」（或整張卡片是企劃書卡片）就讀文件，在卡片上新增代辦事項（只新增；結果留在卡片上，錯誤不影響上傳）。
    plan_sync.run_for_card(card_id, actor, attachment_id=attachment_id)
    return card_payload(card_id, True)


@router.get("/attachments/{attachment_id}")
def download_attachment(attachment_id: int, download: int = 0, user: dict = Depends(require_user)):
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT a.filename, a.content_type, a.content, b.visibility FROM attachments a "
            "JOIN cards c ON c.id = a.card_id JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id "
            "WHERE a.id = %s",
            (attachment_id,),
        )
        row = cur.fetchone()
    if not row or (not is_admin(user) and row["visibility"] != "all"):
        raise ApiError("找不到這個附件（可能已被刪除）", 404)
    inline_type = inline_type_for(row["filename"])
    return Response(
        bytes(row["content"]),
        # 只有白名單內的類型會用它自己的 Content-Type；其他一律 octet-stream，絕不回 text/html 之類。
        media_type=inline_type or "application/octet-stream",
        headers=_file_headers(row["filename"], inline_type, bool(download)),
    )


@router.delete("/attachments/{attachment_id}")
def delete_attachment(attachment_id: int, user: dict = Depends(require_admin)):
    with write_tx() as cur:
        card_id = attachments.delete_attachment(cur, actor_from_session(user), attachment_id)
    return card_payload(card_id, True)


@router.get("/cards/{card_id}/source-attachments/{attachment_id}")
def download_source_attachment(card_id: int, attachment_id: int, download: int = 0, user: dict = Depends(require_user)):
    """需求提報系統那邊的附件：只允許下載「這張卡片的需求快照裡列出的」附件，而且要有權限看需求內容。"""
    if not can_see_request_details(is_admin(user)):
        raise ApiError("沒有權限查看需求內容", 403)
    with transaction() as conn:
        cur = cursor(conn)
        cur.execute(
            "SELECT c.source, c.source_data, b.visibility FROM cards c "
            "JOIN lists l ON l.id = c.list_id JOIN boards b ON b.id = l.board_id WHERE c.id = %s",
            (card_id,),
        )
        card = cur.fetchone()
    if not card or card["source"] != "request" or (not is_admin(user) and card["visibility"] != "all"):
        raise ApiError("找不到這張卡片，或它不是從需求提報系統建立的", 404)
    data = card["source_data"] or {}
    known = {a["id"]: a for a in data.get("attachments", [])}
    for message in data.get("messages", []):
        known.update({a["id"]: a for a in message.get("attachments", [])})
    if attachment_id not in known:
        raise ApiError("這張卡片的需求裡沒有這個附件", 404)
    filename = clean_filename(known[attachment_id]["name"])
    try:
        http_client, upstream = sync_client.open_attachment(attachment_id)
    except SyncError as exc:
        raise ApiError(str(exc), 503) from None
    inline_type = inline_type_for(filename)
    return StreamingResponse(
        upstream.iter_bytes(),
        media_type=inline_type or "application/octet-stream",
        headers=_file_headers(filename, inline_type, bool(download)),
        background=BackgroundTask(lambda: (upstream.close(), http_client.close())),
    )
