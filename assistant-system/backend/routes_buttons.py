"""按鈕（CTA）的路由（V1-S6）：員工點按鈕時記一次；管理者維護按鈕目錄、綁定，並看各按鈕的點擊次數。

按鈕只能從目錄來：網址由管理者輸入、經 buttons.clean_url 驗證（站內路徑或 http(s)）；AI 與知識庫內容都不能產生按鈕。
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from . import button_store, buttons, iam_directory, rag_client
from .config import config
from .routes_admin import require_admin
from .session_auth import require_user

router = APIRouter()
log = logging.getLogger("assistant.buttons")
BUTTON_ID = Path(pattern=buttons.ID_PATTERN.pattern, max_length=40)


@router.post("/api/buttons/{button_id}/click", status_code=204)
async def click(button_id: str = BUTTON_ID, _user: dict = Depends(require_user)):
    """員工點了某顆按鈕：只把這顆今天的次數加一（不記是誰點的、也沒有任何文字）。按鈕不存在回 404。"""
    if not await run_in_threadpool(button_store.record_click, button_id):
        raise HTTPException(status_code=404, detail="找不到這顆按鈕")


def _home_system() -> dict:
    """工具間首頁（中央 IAM 的 /portal）：port 是助理自己知道的，IAM 的系統清單裡沒有它。"""
    return {"id": "portal", "name": "工具間首頁", "url": f"http://{{host}}:{config.iam_public_port}/portal"}


def _role_choices(directory: list[dict] | None, view: dict) -> list[dict]:
    """「誰看得到」可挑的角色：中央 IAM 登記的角色；已經有按鈕在用、但清單裡沒有的角色也列出（標成「自訂」），免得改按鈕時它消失。"""
    roles = [{"role": item["role"], "label": item["label"], "system": system["name"]} for system in (directory or []) for item in system["roles"]]
    known = {item["role"] for item in roles}
    for button in view["buttons"]:
        if button["required_role"] and button["required_role"] not in known:
            known.add(button["required_role"])
            roles.append({"role": button["required_role"], "label": "", "system": "自訂"})
    return roles


async def _document_titles(admin_id: str, view: dict, collections: list[dict]) -> None:
    """綁定到單一文件的，把文件編號換成標題（顯示給管理者看，免得只看到一串編號）。RAG 連不上就不加，畫面退回顯示編號。"""
    bindings = [binding for button in view["buttons"] for binding in button["bindings"]]
    bindings.extend(view["orphan_bindings"])
    wanted: dict[tuple[str, str], set[str]] = {}
    for binding in bindings:
        if binding["external_ref"]:
            wanted.setdefault((binding["system"], binding["collection_key"]), set()).add(binding["external_ref"])
    for (system, key), refs in wanted.items():
        match = next((c for c in collections if c["collection_key"] == key and (not system or c["system"] == system) and c["collection_id"]), None)
        if match is None:
            continue
        try:
            found = await rag_client.list_documents(admin_id, match["collection_id"], refs=sorted(refs))
        except rag_client.RagUnavailable:
            continue
        titles = {item["external_ref"]: item["title"] for item in found["documents"]}
        for binding in bindings:
            if binding["external_ref"] and (binding["system"], binding["collection_key"]) == (system, key):
                binding["document_title"] = titles.get(binding["external_ref"], "")


@router.get("/api/admin/buttons")
async def admin_buttons(days: int = Query(default=30, ge=1, le=365), admin: dict = Depends(require_admin)):
    """按鈕目錄、各自的綁定與最近 days 天的點擊次數，加上管理頁「挑選」要用的清單：管理者自己看得到的知識庫（看得懂的名稱與文件數）、
    工具間的系統（去處）、中央 IAM 的角色。任何一份清單拿不到（RAG、IAM 暫時連不上）就是空的，欄位退回自己輸入，其他照常。"""
    try:
        view = await run_in_threadpool(button_store.admin_view, days)
    except Exception:
        log.exception("buttons admin view failed")
        raise HTTPException(status_code=503, detail="按鈕目錄暫時讀不到，請稍後再試。") from None
    try:
        collections = await rag_client.list_collections(admin["subject_id"])
    except rag_client.RagUnavailable:
        collections = []
    for item in collections:
        item["label"] = buttons.collection_label(item)
    view["collections"] = collections
    directory = await iam_directory.systems()
    view["directory_ok"] = directory is not None
    view["systems"] = [_home_system(), *[
        {"id": item["id"], "name": item["name"], "url": item["url"]}
        for item in (directory or []) if item["url"] and item["id"] != "assistant"
    ]]
    view["roles"] = _role_choices(directory, view)
    await _document_titles(admin["subject_id"], view, collections)
    return view


@router.get("/api/admin/buttons/documents")
async def admin_documents(
    collection_id: UUID, q: str = Query(default="", max_length=100), admin: dict = Depends(require_admin),
):
    """綁單一文件時的文件挑選清單（編號與標題，沒有內容）；q 篩選標題。這位管理者看不到的知識庫一律說找不到。"""
    try:
        return await rag_client.list_documents(admin["subject_id"], str(collection_id), q=q.strip())
    except rag_client.RagNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except rag_client.RagUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


class PreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system: str = Field(default="", max_length=120)
    collection_key: str = Field(min_length=1, max_length=220)
    external_ref: str = Field(default="", max_length=220)
    roles: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]] = Field(default_factory=list, max_length=60)


@router.post("/api/admin/buttons/preview")
async def preview_buttons(body: PreviewBody, _admin: dict = Depends(require_admin)):
    """「試試看」：員工（擁有這些角色）問到這個知識庫（可再指定文件）時，會看到哪些按鈕、沒出現的原因。
    規則跟回答時用的 buttons.pick 完全一樣；不寫入任何東西、不存員工資料。"""
    try:
        catalog, bindings = await run_in_threadpool(button_store.catalog)
    except Exception:
        log.exception("buttons preview failed")
        raise HTTPException(status_code=503, detail="按鈕目錄暫時讀不到，請稍後再試。") from None
    source = {"system": body.system.strip(), "collection_key": body.collection_key.strip(), "external_ref": body.external_ref.strip()}
    return {"limit": buttons.MAX_BUTTONS, "results": buttons.explain(source, catalog, bindings, body.roles)}

class ButtonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=1, max_length=600)
    required_role: str = Field(default="", max_length=120)
    enabled: bool = True


@router.put("/api/admin/buttons/{button_id}")
async def put_button(body: ButtonBody, button_id: str = BUTTON_ID, admin: dict = Depends(require_admin)):
    try:
        values = (buttons.clean_id(button_id), buttons.clean_name(body.name), buttons.clean_url(body.url), buttons.clean_role(body.required_role))
        created = await run_in_threadpool(button_store.upsert, *values, body.enabled, admin["subject_id"])
    except buttons.ButtonError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"id": values[0], "created": created}


@router.delete("/api/admin/buttons/{button_id}")
async def delete_button(button_id: str = BUTTON_ID, _admin: dict = Depends(require_admin)):
    if not await run_in_threadpool(button_store.delete, button_id):
        raise HTTPException(status_code=404, detail="找不到這顆按鈕")
    return {"deleted": True}


class BindingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system: str = Field(default="", max_length=120)
    collection_key: str = Field(min_length=1, max_length=220)
    external_ref: str = Field(default="", max_length=220)


@router.post("/api/admin/buttons/{button_id}/bindings", status_code=201)
async def add_binding(body: BindingBody, button_id: str = BUTTON_ID, _admin: dict = Depends(require_admin)):
    try:
        system, key, ref = buttons.clean_binding(body.system, body.collection_key, body.external_ref)
        created = await run_in_threadpool(button_store.add_binding, button_id, system, key, ref)
    except buttons.ButtonError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"created": created}


@router.delete("/api/admin/bindings/{binding_id}")
async def delete_binding(binding_id: int, _admin: dict = Depends(require_admin)):
    if not await run_in_threadpool(button_store.delete_binding, binding_id):
        raise HTTPException(status_code=404, detail="找不到這筆綁定")
    return {"deleted": True}
