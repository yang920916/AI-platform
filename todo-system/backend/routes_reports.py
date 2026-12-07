"""月報 API：只有管理部（TODO:admin）。

月度摘要的數字由系統從歷史紀錄計算；LLM 底稿另存成只增不改的版本（不滿意可以刪掉那一版）；真正要交出去的月報由
管理部把修改後的 Word 檔繳交到「最終版繳交區」。整理、產生底稿、修改版本、繳交都不改看板、不寫操作歷史，
也不加看板修訂號。底稿與最終版都不會自動寄出或發佈。
"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from . import knowledge_store, learning_jobs, llm, report_content, report_jobs, report_scheduler, report_store, report_submit, reports, schemas
from .changes.attachments import clean_filename
from .config import config
from .errors import ApiError
from .session_auth import require_admin
from .tx import actor_from_session

router = APIRouter(prefix="/api/reports")

DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _month(text: str):
    month = reports.parse_month(text)
    if month > reports.current_month():
        raise ApiError("還沒到的月份不能整理", 422)
    return month


def _view(month, snapshot):
    return {"month": reports.month_key(month), "isCurrent": month == reports.current_month(), "snapshot": snapshot}


@router.get("/months")
def months(_admin: dict = Depends(require_admin)):
    """有歷史紀錄的月份（新的在前）與各月整理狀態，以及每月自動整理的狀態。"""
    return {"months": reports.list_months(), "auto": report_scheduler.status()}


# ── 草稿的設定與 LLM（路徑要放在 /{month} 之前，不然會被當成月份）──────────────────

@router.get("/llm")
def llm_status(_admin: dict = Depends(require_admin)):
    """LLM 設好了沒（只回模型名稱，不含網址與金鑰）。"""
    return llm.settings_view()


@router.post("/llm/test")
def llm_test(_admin: dict = Depends(require_admin)):
    """設定頁的「測試連線」：真的叫模型回一次。這只是測試，不寫任何資料。"""
    return llm.check_connection()


@router.get("/settings")
def get_report_settings(_admin: dict = Depends(require_admin)):
    return report_store.get_settings()


@router.put("/settings")
def put_report_settings(body: schemas.ReportSettings, user: dict = Depends(require_admin)):
    return report_store.save_settings(body.teamName, body.axes, body.systems, actor_from_session(user)["username"])


@router.get("/{month}")
def get_report(month: str, _admin: dict = Depends(require_admin)):
    parsed = _month(month)
    return _view(parsed, reports.load_snapshot(parsed))


@router.post("/{month}/refresh")
def refresh_report(month: str, user: dict = Depends(require_admin)):
    """整理（還沒有快照）或重新整理（覆蓋）這個月的摘要。"""
    parsed = _month(month)
    actor = actor_from_session(user)
    payload = reports.build_snapshot(parsed)
    payload["generatedByName"] = actor["name"]  # 畫面顯示「誰按的」用姓名；資料表的 generated_by 仍是帳號
    reports.save_snapshot(parsed, payload, actor["username"], overwrite=True)
    return _view(parsed, reports.load_snapshot(parsed))


@router.get("/{month}/export.docx")
def export_report(month: str, _admin: dict = Depends(require_admin)):
    """把存好的快照匯出成 Word 底稿（用快照而不是即時重算：月報的依據不會在匯出時悄悄變掉）。"""
    parsed = _month(month)
    snapshot = reports.load_snapshot(parsed)
    if snapshot is None:
        raise ApiError("這個月份還沒有整理，請先按「整理這個月」。", 409)
    try:
        from . import report_docx

        content = report_docx.build_docx(snapshot)
    except ImportError:
        return JSONResponse({"detail": "伺服器沒有安裝 python-docx，無法匯出 Word。"}, status_code=503)
    return Response(
        content, media_type=DOCX_TYPE,
        headers={"Content-Disposition": f'attachment; filename="todo-report-{reports.month_key(parsed)}.docx"'},
    )


# ── 月報草稿（LLM）──────────────────────────────────────────────────────

def _draft_or_404(month, version: int) -> dict:
    draft = report_store.get_draft(month, version)
    if draft is None:
        raise ApiError("找不到這個版本的草稿", 404)
    return draft


@router.post("/{month}/draft/generate", status_code=202)
def generate_draft(month: str, user: dict = Depends(require_admin)):
    """請 LLM 產生這個月的月報草稿：在背景執行（顯示進度），完成後是一個新的草稿版本。草稿不會自動寄出或發佈。"""
    return {"job": report_jobs.start(_month(month), user)}


@router.get("/{month}/draft/job")
def draft_job(month: str, _admin: dict = Depends(require_admin)):
    """這個月份最近一次產生草稿的工作與進度（畫面進行中時每幾秒問一次）。"""
    return {"job": report_store.latest_job(_month(month))}


@router.get("/{month}/drafts")
def list_drafts(month: str, _admin: dict = Depends(require_admin)):
    return {"drafts": report_store.list_drafts(_month(month)), "settings": report_store.get_settings(), "llm": llm.settings_view()}


@router.get("/{month}/drafts/{version}")
def get_draft(month: str, version: int, _admin: dict = Depends(require_admin)):
    return _draft_or_404(_month(month), version)


@router.post("/{month}/drafts", status_code=201)
def save_draft(month: str, body: schemas.ReportDraftSave, user: dict = Depends(require_admin)):
    """把人修改後的內容存成一個新版本（舊版本都留著）。依據沿用 baseVersion 那一版；不能憑空新增依據。"""
    parsed = _month(month)
    base = _draft_or_404(parsed, body.baseVersion)
    settings = report_store.get_settings()
    content = report_content.normalize(body.content, axes=settings["axes"], known_refs=set(base["facts"]), enforce_basis=False)
    actor = actor_from_session(user)
    version = report_store.create_draft(parsed, "manual", content, base["facts"], base["model"], actor["username"], actor["name"])
    return _draft_or_404(parsed, version)


@router.delete("/{month}/drafts/{version}")
def delete_draft(month: str, version: int, user: dict = Depends(require_admin)):
    """刪掉這一版底稿（軟刪除：畫面上看不到，資料仍留著，記得是誰刪的）。版本號不會被重複使用。"""
    parsed = _month(month)
    _draft_or_404(parsed, version)
    report_store.delete_draft(parsed, version, actor_from_session(user)["username"])
    return {"drafts": report_store.list_drafts(parsed)}


@router.get("/{month}/drafts/{version}/export.docx")
def export_draft(month: str, version: int, _admin: dict = Depends(require_admin)):
    """把這個版本匯出成 Word 底稿（管理部現行月報的骨架）：標題帶「（草稿）」，待確認的段落用【待確認】標出來。改完請到「最終版繳交區」繳交。"""
    parsed = _month(month)
    draft = _draft_or_404(parsed, version)
    try:
        from . import report_docx

        content = report_docx.build_draft_docx(draft, report_store.get_settings(), reports.month_key(parsed))
    except ImportError:
        return JSONResponse({"detail": "伺服器沒有安裝 python-docx，無法匯出 Word。"}, status_code=503)
    return Response(
        content, media_type=DOCX_TYPE,
        headers={"Content-Disposition": f'attachment; filename="todo-report-{reports.month_key(parsed)}-v{version}-draft.docx"'},
    )


# ── 最終版繳交區 ────────────────────────────────────────────────────────

@router.get("/{month}/finals")
def list_finals(month: str, _admin: dict = Depends(require_admin)):
    """這個月繳交過的最終版（新的在前，第一筆是目前的最終版；撤回的不列）。"""
    return _finals_view(_month(month))


def _finals_view(parsed, **extra):
    """繳交清單，每一筆帶上它最近一次「最終版學習」的結果（還沒學、學習中、完成與新增幾條…）。"""
    learning = knowledge_store.report_learning(reports.month_key(parsed))
    finals = [{**item, "learning": learning.get(item["version"])} for item in report_store.list_finals(parsed)]
    return {"finals": finals, "llmConfigured": llm.settings_view()["configured"], **extra}


def _start_learning(parsed, version: int, actor: dict) -> dict:
    """繳交後自動學習；學習沒辦法開始（LLM 沒設定、正有別的學習在進行）不影響繳交本身，只回報原因。"""
    try:
        learning_jobs.start_report(reports.month_key(parsed), version, actor["username"], actor["name"])
        return {"started": True, "reason": ""}
    except ApiError as error:
        return {"started": False, "reason": error.message}


@router.post("/{month}/finals", status_code=201)
async def submit_final(month: str, request: Request, name: str = "", note: str = "", basedOn: int | None = None, user: dict = Depends(require_admin)):
    """繳交最終版：內容就是請求本文（Word 檔的原始位元組），檔名放在查詢參數 name（比照附件上傳，不需要 multipart）。
    檔案原樣保存、同時抽出純文字；目前只保存，不會自動學習或傳到任何地方。舊的繳交都保留，最新一筆是目前的最終版。"""
    parsed = _month(month)
    filename = clean_filename(name)
    report_submit.check_filename(filename)
    limit = config.max_upload_bytes
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > limit:
        raise ApiError(f"檔案太大，上限 {limit // (1024 * 1024)} MB", 413)
    content = await request.body()
    if len(content) > limit:
        raise ApiError(f"檔案太大，上限 {limit // (1024 * 1024)} MB", 413)
    note = " ".join(note.split())
    if len(note) > 500:
        raise ApiError("說明最多 500 個字", 422)
    if basedOn is not None and report_store.get_draft(parsed, basedOn) is None:
        raise ApiError("找不到你選的那一版底稿", 422)
    text = report_submit.extract_text(content)
    actor = actor_from_session(user)
    version = report_store.add_final(parsed, filename, content, text, note, basedOn, actor["username"], actor["name"])
    return _finals_view(parsed, learning=_start_learning(parsed, version, actor))


@router.get("/{month}/finals/{version}/download")
def download_final(month: str, version: int, _admin: dict = Depends(require_admin)):
    stored = report_store.get_final_file(_month(month), version)
    if stored is None:
        raise ApiError("找不到這一筆繳交（可能已被撤回）", 404)
    return Response(
        stored["content"], media_type=DOCX_TYPE,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(stored['filename'])}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{month}/finals/{version}")
def withdraw_final(month: str, version: int, user: dict = Depends(require_admin)):
    """撤回一筆繳交（只標記，不刪；這一筆從清單消失，前一筆成為目前的最終版）。"""
    parsed = _month(month)
    if not report_store.withdraw_final(parsed, version, actor_from_session(user)["username"]):
        raise ApiError("找不到這一筆繳交", 404)
    return _finals_view(parsed)


@router.post("/{month}/finals/{version}/learn", status_code=202)
def learn_final(month: str, version: int, user: dict = Depends(require_admin)):
    """讓系統學習這一筆最終版（寫法、知識、管理部的人與職責，寫進管理部知識庫）：自動學習沒開始或失敗時用這個重新學。在背景執行。"""
    parsed = _month(month)
    if report_store.get_final_file(parsed, version) is None:
        raise ApiError("找不到這一筆繳交（可能已被撤回）", 404)
    actor = actor_from_session(user)
    run = learning_jobs.start_report(reports.month_key(parsed), version, actor["username"], actor["name"])
    return {"run": run}
