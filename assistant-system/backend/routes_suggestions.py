"""引導發言與查看原文的路由（V1-S6）。都是提問者本人的身分：建議問題與原文能不能看，由 RAG 每次依這位員工的權限決定。"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from . import rag_client, suggestions
from .config import config
from .session_auth import require_user

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}


@router.get("/api/suggestions")
async def opening_suggestions(response: Response, user: dict = Depends(require_user)):
    """開窗時的建議問題（最多 4 個，每次不完全一樣）。任何問題都只是回空清單，不能擋住畫面。"""
    response.headers.update(NO_STORE)
    return {"suggestions": await suggestions.opening(user["subject_id"])}


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 員工正在輸入的字。只拿去比對現成的建議問題，不呼叫 AI、不存起來、不寫進任何紀錄。
    q: str = Field(default="", max_length=200)


@router.post("/api/suggestions/search")
async def search_suggestions(body: SearchRequest, response: Response, user: dict = Depends(require_user)):
    response.headers.update(NO_STORE)
    return {"suggestions": await suggestions.typeahead(user["subject_id"], body.q)}


@router.get("/api/sources/document")
async def source_document(
    response: Response,
    collection_id: UUID,
    ref: str = Query(min_length=1, max_length=512),
    user: dict = Depends(require_user),
):
    """「查看原文」：這位員工看得到的那份文件全文（沒有權限與不存在一律 404）。文件內容只轉給本人，不存、不記錄。"""
    response.headers.update(NO_STORE)
    try:
        data = await rag_client.document(user["subject_id"], str(collection_id), ref)
    except rag_client.RagNotFound:
        raise HTTPException(status_code=404, detail="找不到這份文件，或你沒有權限查看") from None
    except rag_client.RagUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    content = data["content"]
    limit = config.source_max_chars
    return {
        "title": data["title"], "collection_key": data["collection_key"],
        "content": content[:limit], "truncated": len(content) > limit, "total_chars": len(content),
    }
