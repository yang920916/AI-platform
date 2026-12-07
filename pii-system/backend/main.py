import os
import base64
import hashlib
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.parse import quote, urlencode
import jwt
import requests
from fastapi import Cookie, FastAPI, File, Form, Request, UploadFile, HTTPException, Depends, Response
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from typing import Dict, Any, Optional

from backend.config import config, save_ollama_overrides, verify_internal_api_key
from backend.database import iam_db
from backend.auth import create_access_token, decode_token, get_current_user, require_admin
from backend.central_audit import fetch_central_audit_logs
from backend.maintenance import is_maintenance_mode
from backend.ollama_client import OllamaClient
from backend import queue_client
from backend.pii_engine import pii_engine
from backend.file_handler import file_handler
from backend.audit_logger import audit_logger
from backend.chat_tuner import chat_tuner


@asynccontextmanager
async def lifespan(_app: FastAPI):
    iam_db.initialize()
    try:
        yield
    finally:
        iam_db.close()

# 目前還沒有實際上線資料可以參考典型資料集大小，先抓一個保守值：資料集會
# 整批載進記憶體處理（見下面 process_deidentification），100MB 的 CSV/XLSX
# 用 pandas 解析後常常會膨脹到好幾倍大小，跟 compose.yaml 的
# PII_MEM_LIMIT（預設 2GB）要留有餘裕。之後如果實際資料集常態性比這
# 個大，把根目錄 .env 的 PII_MAX_UPLOAD_MB 跟 PII_MEM_LIMIT
# 一起調高。
PII_MAX_UPLOAD_MB = int(os.getenv("PII_MAX_UPLOAD_MB", "100"))
PII_MAX_UPLOAD_BYTES = PII_MAX_UPLOAD_MB * 1024 * 1024

app = FastAPI(
    title="示範科技 PII 資料去識別化與假資料生成系統",
    description="Ching Ta Cyber Enterprise PII De-identification Platform with Local Ollama LLM",
    version="2.0.0",
    lifespan=lifespan,
)

# 暫存處理中的資料 (In-memory cache for demo/session)
SESSION_CACHE: Dict[str, Dict[str, Any]] = {}

# 維護模式只擋一般使用者實際會用到的工作區端點，不擋登入/登出流程、
# /api/admin/*（管理者本來就有自己的權限檢查）與靜態檔案——不然開了維護
# 模式之後，連管理者自己都沒辦法登入或使用管理主控台。
MAINTENANCE_GATED_PATHS = {
    "/api/deidentify/process",
    "/api/deidentify/chat-tune",
    "/api/deidentify/export",
}


def _role_from_request(request: Request) -> str | None:
    """比照 get_current_user() 找 JWT 的兩個位置，但只用來判斷維護模式
    要不要放行——驗證失敗就當作不是管理者，交給原本的 get_current_user
    依賴項去處理真正的登入驗證與錯誤訊息。"""
    auth_header = request.headers.get("authorization", "")
    jwt_token = auth_header[7:] if auth_header.lower().startswith("bearer ") else None
    jwt_token = jwt_token or request.cookies.get("pii_session")
    if not jwt_token:
        return None
    try:
        return decode_token(jwt_token).get("role")
    except HTTPException:
        return None


@app.middleware("http")
async def maintenance_gate(request: Request, call_next):
    if request.url.path in MAINTENANCE_GATED_PATHS and _role_from_request(request) != "admin":
        if await is_maintenance_mode(config.iam_internal_url, config.oauth_client_id):
            return JSONResponse(
                {"detail": "去識別化系統目前正在進行維護，暫時無法使用，請稍後再試。", "maintenance_mode": True},
                status_code=503,
            )
    return await call_next(request)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/maintenance-status")
async def maintenance_status():
    """讓前端在載入頁面時就能查詢目前是否處於維護模式，不需要登入。"""
    return {"maintenance_mode": await is_maintenance_mode(config.iam_internal_url, config.oauth_client_id)}

# ----------------- Auth Endpoints -----------------

# 中央 IAM 的 port 是固定的，但主機名稱要看使用者這次是打 app-server 還是
# IP 進來這個系統，跳轉去中央 IAM、以及事後中央 IAM 把使用者導回來時都要
# 用同一個網址，Session Cookie 才不會因為網址換了一次就對不上、被迫重新
# 登入。config.iam_url／config.oauth_redirect_uri 不再直接拿來組給瀏覽器
# 看的網址。


def request_hostname(request: Request) -> str:
    """從請求的 Host 標頭取出純主機名稱（去掉 port）。Nginx 已經把使用者
    瀏覽器實際打的 Host 原封不動轉過來，可以直接信任這個值。"""
    host_header = request.headers.get("host", "")
    return host_header.rsplit(":", 1)[0] if ":" in host_header else host_header


def iam_public_origin(request: Request) -> str:
    return f"{request.url.scheme}://{request_hostname(request)}:{config.iam_public_port}"


def own_origin(request: Request) -> str:
    return f"{request.url.scheme}://{request.headers.get('host', '')}"


def oauth_redirect_uri(request: Request) -> str:
    return f"{own_origin(request)}/api/auth/sso/callback"


@app.get("/api/auth/home")
def central_home(request: Request):
    return RedirectResponse(f"{iam_public_origin(request)}/portal", status_code=303)

@app.get("/api/auth/sso/start")
def sso_start(request: Request):
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    now = int(time.time())
    transaction = jwt.encode(
        {"state": state, "verifier": verifier, "iat": now, "exp": now + 300},
        config.jwt_secret, algorithm=config.jwt_algorithm,
    )
    params = urlencode({
        "client_id": config.oauth_client_id,
        "redirect_uri": oauth_redirect_uri(request),
        "response_type": "code",
        "scope": "openid profile roles",
        "state": state,
        "nonce": secrets.token_urlsafe(18),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    response = RedirectResponse(f"{iam_public_origin(request)}/authorize?{params}", status_code=303)
    response.set_cookie(
        "pii_sso_tx", transaction, max_age=300, httponly=True,
        secure=config.secure_cookie, samesite="lax",
    )
    return response


class SessionMarkerUnavailable(Exception):
    """向中央 IAM 要「目前唯一有效登入」標記時失敗（逾時、連不上、非 200）。

    跟「使用者根本沒有有效登入」是兩回事：呼叫端要能分開處理——登入
    當下遇到這個要直接擋下登入（fail-closed，因為同一個 callback 流程
    剛剛才證明中央 IAM 是連得到的，這時連不到通常代表更嚴重的問題）；
    但定期輪詢（/api/auth/session-check）遇到這個要當作「先不用管」
    （fail-open，避免暫時性網路問題被誤判成帳號被別的裝置登出）。"""


def fetch_session_marker(user_id: str) -> str | None:
    try:
        response = requests.post(
            f"{config.iam_internal_url}/api/session-marker",
            data={
                "client_id": config.oauth_client_id,
                "client_secret": config.oauth_client_secret,
                "user_id": user_id,
            },
            timeout=5,
        )
    except requests.RequestException as exc:
        raise SessionMarkerUnavailable(str(exc)) from exc
    if response.status_code != 200:
        raise SessionMarkerUnavailable(f"status {response.status_code}")
    return response.json().get("marker")


@app.get("/api/auth/sso/callback")
def sso_callback(
    request: Request, code: str, state: str,
    pii_sso_tx: str | None = Cookie(default=None),
):
    if not pii_sso_tx:
        raise HTTPException(400, "SSO 交易不存在或已過期")
    try:
        transaction = jwt.decode(
            pii_sso_tx, config.jwt_secret, algorithms=[config.jwt_algorithm]
        )
    except jwt.PyJWTError:
        raise HTTPException(400, "SSO 交易無效")
    if not secrets.compare_digest(transaction["state"], state):
        raise HTTPException(400, "SSO state 驗證失敗")
    try:
        token_response = requests.post(
            f"{config.iam_internal_url}/oauth/token",
            data={
                "grant_type": "authorization_code", "code": code,
                "client_id": config.oauth_client_id,
                "client_secret": config.oauth_client_secret,
                "redirect_uri": oauth_redirect_uri(request),
                "code_verifier": transaction["verifier"],
            },
            timeout=5,
        )
        token_response.raise_for_status()
        tokens = token_response.json()
        profile_response = requests.get(
            f"{config.iam_internal_url}/userinfo",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
            timeout=5,
        )
        profile_response.raise_for_status()
        profile = profile_response.json()
    except (requests.RequestException, KeyError, ValueError):
        raise HTTPException(502, "無法向中央 IAM 驗證登入結果")
    roles = set(profile.get("roles", []))
    # pii:admin 本身就該足以放行——管理者權限理應涵蓋一般使用者能做
    # 的事，不該因為忘記額外勾 pii:user 就被擋在外面（曾經真的發生
    # 過：只給 admin、沒給 user，結果連自己都進不去）。
    if "pii:user" not in roles and "pii:admin" not in roles:
        raise HTTPException(403, "中央帳號未獲授權使用去識別化系統")
    local_role = "admin" if "pii:admin" in roles else "user"
    app_user = iam_db.upsert_app_user(
        profile["sub"], profile["preferred_username"], profile["name"], local_role
    )
    if not app_user["is_active"]:
        raise HTTPException(403, "此帳號未獲准使用去識別化系統")
    user = {
        "id": app_user["id"], "username": app_user["username"],
        "display_name": app_user["display_name"], "role": app_user["role"],
    }
    try:
        central_marker = fetch_session_marker(profile["sub"])
    except SessionMarkerUnavailable:
        raise HTTPException(503, "無法確認中央登入狀態，請稍後再試")
    session_token = create_access_token(user, central_marker)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        "pii_session", session_token, max_age=config.session_hours * 3600,
        httponly=True, secure=config.secure_cookie, samesite="lax", path="/",
    )
    response.delete_cookie("pii_sso_tx")
    audit_logger.log(user["username"], user["role"], "中央 SSO 登入")
    return response

@app.get("/api/auth/me")
def get_me(user: dict = Depends(get_current_user)):
    return {key: value for key, value in user.items() if key != "session_id"}


@app.get("/api/auth/session-check")
def session_check(user: dict = Depends(get_current_user)):
    """前端每隔一段時間輪詢一次：這個裝置目前的登入，是不是還跟中央 IAM
    那邊「目前唯一有效的登入」對得起來。對不起來代表帳號在別的裝置重新
    登入過，這裡順手把本地 session 收回，前端看到 kicked:true 就導去
    登入畫面顯示明確原因，不用等使用者自己操作到一半才發現被登出。"""
    stored_marker = iam_db.get_session_central_marker(user["session_id"])
    try:
        current_marker = fetch_session_marker(user["subject"])
    except SessionMarkerUnavailable:
        return {"kicked": False}
    kicked = current_marker != stored_marker
    if kicked:
        iam_db.revoke_session(user["session_id"])
    return {"kicked": kicked}


@app.get("/api/auth/sso/logout")
def sso_logout(request: Request, user: dict = Depends(get_current_user)):
    iam_db.revoke_session(user["session_id"])
    # 導回 /logged-out 這個獨立的靜態確認頁，而不是 SPA 首頁「/」——「/」
    # 會載入 app.js，一登出 cookie 就沒了，若這時維護模式剛好開著，
    # initApp() 的維護檢查會插進來決定畫面，登出這件事本身反而變得不可靠。
    # /logged-out 完全不跑那段 JS，單純確認登出，不受維護模式影響，
    # 比照會議系統 gateway.py 的 /logged-out 設計。
    public_root = f"{own_origin(request)}/logged-out"
    target = urlencode({"post_logout_redirect_uri": public_root})
    response = RedirectResponse(f"{iam_public_origin(request)}/logout?{target}", status_code=303)
    response.delete_cookie("pii_session", path="/")
    return response


@app.get("/logged-out", response_class=HTMLResponse, include_in_schema=False)
def logged_out():
    return """
    <!doctype html><html lang="zh-TW"><head><meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>已登出｜示範科技 PII 個資去識別化平台</title>
    <link rel="icon" href="/favicon.ico?v=20260904" sizes="any">
    <link rel="icon" type="image/png" sizes="64x64" href="/static/favicon.png?v=20260904">
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=Outfit:wght@400;600;700;800&display=swap" rel="stylesheet">
    <link rel="stylesheet" href="/styles.css">
    </head><body class="dark-theme">
    <main class="main-container">
      <section id="login-view" class="view-section active">
        <div class="login-card glass-panel">
          <div class="login-header">
            <div class="login-logo-wrapper"><img src="/logo.png" alt="示範科技" class="login-logo-img"></div>
            <h2>✅ 已完成登出</h2>
            <p class="subtitle">您已成功登出去識別化系統，可以改用其他帳號重新登入。</p>
          </div>
          <div style="display:flex;flex-direction:column;gap:12px;margin-top:10px">
            <a class="btn btn-primary btn-block glow-btn" href="/api/auth/sso/start">使用其他帳號登入</a>
            <a class="btn btn-outline-primary btn-block" href="/api/auth/home">🏠 返回主頁</a>
          </div>
        </div>
      </section>
    </main>
    </body></html>
    """

# ----------------- User Workspace Endpoints -----------------

@app.post("/api/deidentify/process")
async def process_deidentification(
    file: UploadFile = File(...),
    custom_instruction: Optional[str] = Form(None),
    user: dict = Depends(get_current_user)
):
    """
    上傳檔案並執行 PII 去識別化與對應假資料生成，custom_instruction 為選填的
    調整指令（例如「把姓名都改成王某某」）——讓使用者一開始就能講清楚希望
    呈現的結果，不用先看完用預設規則產生的假資料、再另外走一次 LLM 對話
    微調。這條路徑套用的邏輯跟 /api/deidentify/chat-tune 完全共用同一份
    chat_tuner，行為保證一致。
    """
    # 邊讀邊累計大小、超過上限就中止，不要先把整個檔案讀進記憶體才檢查——
    # 那樣上限還沒生效，記憶體就已經被超大檔案吃光了。
    chunk_size = 1024 * 1024
    buffer = bytearray()
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > PII_MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"上傳檔案超過系統上限（{PII_MAX_UPLOAD_MB}MB），請減少資料量後再上傳，如需調整上限請聯絡系統管理者。",
            )
    content = bytes(buffer)
    filename = file.filename
    
    # 1. 解析檔案內容
    raw_rows, file_type = file_handler.parse_file(content, filename)
    if not raw_rows:
        raise HTTPException(status_code=400, detail="上傳檔案無有效內容或格式無法解析")

    # 2. 執行去識別化引擎
    mock_rows, mapping_dict = pii_engine.process_dataset(raw_rows)

    # 2.4 這次上傳就是排隊機制裡的一個「案件」：job_id 是新產生、明確的
    #     案件識別（不是沿用 session_id——同一個使用者的下一次上傳要算
    #     新案件），priority 存進 SESSION_CACHE，讓後續 /api/deidentify/
    #     chat-tune 的多輪對話能重用同一個 priority，符合「以案件為單位，
    #     可能多次呼叫 API 但算作一單位」。
    job_id = uuid.uuid4().hex
    priority, queue_case_id = await queue_client.register_case(job_id, user["username"])
    print(f"[queue] 案件註冊 job_id={job_id} priority={priority} case_id={queue_case_id}")
    await queue_client.mark_case_status(queue_case_id, "running")

    # 2.5 若使用者一開始就附上調整指令，直接在快取前套用，結果就是使用者
    #     最終想要的樣子，不用再另外跑一次聊天視窗微調。
    tune_message = None
    if custom_instruction and custom_instruction.strip():
        client = OllamaClient(base_url=config.ollama_url, api_key=config.api_key)
        mock_rows, tune_message = chat_tuner.tune_mock_data(
            current_rows=mock_rows,
            user_prompt=custom_instruction.strip(),
            ollama_client=client,
            model=config.selected_model,
            priority=priority,
        )

    # 3. 快取至 Session (對應 user)
    session_id = f"session_{user['username']}"
    SESSION_CACHE[session_id] = {
        "filename": filename,
        "file_type": file_type,
        "raw_rows": raw_rows,
        "mock_rows": mock_rows,
        "mapping_dict": mapping_dict,
        "job_id": job_id,
        "priority": priority,
        "queue_case_id": queue_case_id,
    }
    await queue_client.mark_case_status(queue_case_id, "completed")

    # 4. 寫入審計日誌
    audit_logger.log(
        username=user["username"],
        role=user["role"],
        action="去識別化處理",
        filename=filename,
        row_count=len(raw_rows),
        model_used=config.selected_model,
        details=(
            f"完成 {len(raw_rows)} 筆資料去識別化，偵測替換 {len(mapping_dict)} 筆敏感 Key/Value 對"
            + (f"；套用初始調整指令: {custom_instruction.strip()}" if custom_instruction and custom_instruction.strip() else "")
        )
    )

    # 5. 回傳對照結果
    return {
        "success": True,
        "filename": filename,
        "tune_message": tune_message,
        "total_rows": len(raw_rows),
        "detected_pii_count": len(mapping_dict),
        "mapping_dict": mapping_dict,
        "preview_raw": raw_rows[:20],
        "preview_mock": mock_rows[:20]
    }

class ChatTuneRequest(BaseModel):
    prompt: str

@app.post("/api/deidentify/chat-tune")
def chat_tune(req: ChatTuneRequest, user: dict = Depends(get_current_user)):
    """
    一般使用者透過 LLM 對話介面動態微調去識別化後的假資料
    """
    session_id = f"session_{user['username']}"
    cache = SESSION_CACHE.get(session_id)
    if not cache or "mock_rows" not in cache:
        raise HTTPException(status_code=400, detail="請先上傳並執行去識別化處理")

    client = OllamaClient(base_url=config.ollama_url, api_key=config.api_key)
    # 沿用上傳當下註冊的同一個 priority（cache["priority"]），這裡不重新
    # 註冊案件——同一案件的多輪對話微調算同一個排隊單位。這次對話期間
    # 案件真的在等 AI 回應，回報 running；回應完立刻回報 completed，
    # 反映「案件目前是不是真的在等 AI 回應」（跟 process_deidentification
    # 同一套邏輯，只是這裡是同步路由，用 mark_case_status_sync）。
    queue_case_id = cache.get("queue_case_id")
    queue_client.mark_case_status_sync(queue_case_id, "running")
    updated_rows, msg = chat_tuner.tune_mock_data(
        current_rows=cache["mock_rows"],
        user_prompt=req.prompt,
        ollama_client=client,
        model=config.selected_model,
        priority=cache.get("priority"),
    )
    queue_client.mark_case_status_sync(queue_case_id, "completed")

    # 更新快取
    cache["mock_rows"] = updated_rows

    audit_logger.log(
        username=user["username"],
        role=user["role"],
        action="LLM 對話微調假資料",
        filename=cache.get("filename", "-"),
        row_count=len(updated_rows),
        model_used=config.selected_model,
        details=f"對話指令: {req.prompt}"
    )

    return {
        "success": True,
        "message": msg,
        "preview_mock": updated_rows[:20]
    }


@app.post("/api/internal/queue/priority-changed")
async def internal_queue_priority_changed(request: Request):
    """插隊交換 priority 生效時，central-iam 會呼叫這裡回報「這個案件
    （用 job_id 識別）的新 priority 是多少」。這個系統目前沒有像
    meeting-system 那樣在本地端追蹤每次 Gateway 呼叫的 task_id，沒有東西
    可以回頭同步已經送出去的請求——先做成空實作，讓 central-iam 那邊的
    最佳努力通知不會因為 404 被當成錯誤，之後真的要補上 task_id 追蹤時
    再擴充這裡的邏輯。伺服器對伺服器呼叫，用共用密鑰驗證，不走瀏覽器
    session。"""
    if not verify_internal_api_key(request.headers.get("X-Internal-Api-Key", "")):
        raise HTTPException(status_code=401, detail="unauthorized")
    return {
        "ok": True,
        "synced_task_count": 0,
        "message": "pii 尚未追蹤 task_id，交換已在佇列生效，僅無法同步已送出的請求。",
    }


def content_disposition(filename: str) -> str:
    """
    組出符合 RFC 6266 的 Content-Disposition 標頭值。HTTP 標頭只能是
    Latin-1，上傳的原始檔名一旦含中文（幾乎必然，例如「去識別化測試資料.csv」），
    直接塞進 f-string 組出來的標頭在 Starlette 內部編碼時就會丟
    UnicodeEncodeError——不是匯出邏輯本身壞掉，是整個回應在送出前就先炸了，
    所以無論選哪種格式都匯出不了。用 ASCII 保底檔名 + filename*=UTF-8''
    的 percent-encoding 附上真正的檔名，新版瀏覽器都吃 filename*，舊工具
    則退回看得懂的保底檔名。
    """
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii").strip() or "download"
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quote(filename)}'


@app.get("/api/deidentify/export")
def export_file(export_target: str = "data", format: str = "csv", user: dict = Depends(get_current_user)):
    """
    匯出去識別化後的假資料檔案 (export_target=data) 或 對照表 (export_target=mapping)
    """
    session_id = f"session_{user['username']}"
    cache = SESSION_CACHE.get(session_id)
    if not cache:
        raise HTTPException(status_code=400, detail="無可供導出的資料紀錄，請先上傳檔案")

    original_filename = cache.get("filename", "deidentified_data")
    base_name = original_filename.rsplit('.', 1)[0]

    if export_target == "mapping":
        mapping_list = [{"Original_PII": k, "Deidentified_Mock": v} for k, v in cache.get("mapping_dict", {}).items()]
        file_bytes = file_handler.export_dataset(mapping_list, format)
        out_filename = f"{base_name}_mapping.{format}"
    else:
        file_bytes = file_handler.export_dataset(cache.get("mock_rows", []), format)
        out_filename = f"{base_name}_deidentified.{format}"

    audit_logger.log(
        username=user["username"],
        role=user["role"],
        action=f"導出{export_target.upper()}檔案",
        filename=out_filename,
        row_count=len(cache.get("mock_rows", [])),
        details=f"匯出格式: {format.upper()}"
    )

    return Response(
        content=file_bytes,
        media_type="application/octet-stream",
        headers={"Content-Disposition": content_disposition(out_filename)}
    )

# ----------------- Admin Control Endpoints -----------------

class OllamaConfigUpdate(BaseModel):
    ollama_url: Optional[str] = None
    api_key: Optional[str] = None
    selected_model: Optional[str] = None
    system_prompt: Optional[str] = None

def _mask_api_key(key: str) -> str:
    """只給管理者一個「這是不是我以為的那把金鑰」的視覺提示，不是拿來
    還原原始金鑰用——前後各留幾碼，中間全部用圓點蓋掉；太短（不像正常
    金鑰格式）就整串蓋掉，不要冒著洩漏大半組金鑰的風險。"""
    if len(key) <= 10:
        return "••••••••"
    return f"{key[:6]}…{key[-4:]}"

@app.get("/api/admin/ollama/config")
def get_ollama_config(admin: dict = Depends(require_admin)):
    # api_key 絕對不能原封不動回傳給瀏覽器——這支端點在載入管理頁面時
    # 就會被呼叫，回傳原始金鑰等於每次開這頁都把金鑰送到前端、塞進
    # type="password" 欄位，還會觸發瀏覽器「要不要儲存密碼」的提示。
    # 只回傳「有沒有設定」跟一個遮罩過的提示字串，前端拿這個判斷要不要
    # 顯示 placeholder，不會拿到可以直接用的完整金鑰。
    return {
        "ollama_url": config.ollama_url,
        "api_key_set": bool(config.api_key),
        "api_key_preview": _mask_api_key(config.api_key) if config.api_key else "",
        "selected_model": config.selected_model,
        "system_prompt": config.system_prompt
    }

@app.post("/api/admin/ollama/config")
def update_ollama_config(req: OllamaConfigUpdate, admin: dict = Depends(require_admin)):
    if req.ollama_url is not None:
        config.ollama_url = req.ollama_url
    # 這裡刻意用真值判斷，不是 is not None：因為 GET 不再回傳原始金鑰，
    # 前端的欄位預設一定是空的，使用者「沒有要改金鑰」時送出的表單本來
    # 就會帶一個空字串——如果照舊用 is not None，每次儲存其他欄位（例如
    # 只是想改模型）都會把已經存好的金鑰覆蓋成空字串，把系統弄壞。
    if req.api_key:
        config.api_key = req.api_key
    if req.selected_model is not None:
        config.selected_model = req.selected_model
    if req.system_prompt is not None:
        config.system_prompt = req.system_prompt

    # 寫進 /app/data 底下的 JSON 檔（有掛實體 volume，容器重建/重啟都還在），
    # 「儲存設定」才是真的持久化，不是只改到這次 process 的記憶體，下次
    # 啟動時管理者不用再重新輸入一次。
    save_ollama_overrides({
        "ollama_url": config.ollama_url,
        "api_key": config.api_key,
        "selected_model": config.selected_model,
        "system_prompt": config.system_prompt,
    })

    audit_logger.log(
        username=admin["username"],
        role=admin["role"],
        action="更新 Ollama API 系統設定",
        details=f"Ollama URL: {config.ollama_url}, Model: {config.selected_model}"
    )
    return {"success": True, "message": "Ollama 系統設定已成功更新", "config": get_ollama_config(admin)}

@app.post("/api/admin/ollama/test")
def test_ollama_connection(req: OllamaConfigUpdate, admin: dict = Depends(require_admin)):
    url = req.ollama_url or config.ollama_url
    key = req.api_key or config.api_key
    client = OllamaClient(base_url=url, api_key=key)
    res = client.test_connection()
    return res

@app.get("/api/admin/ollama/models")
def get_ollama_models(admin: dict = Depends(require_admin)):
    client = OllamaClient(base_url=config.ollama_url, api_key=config.api_key)
    models = client.fetch_models()
    return {"models": models}

# 登入／登出屬於帳號系統本身的事件，不是「對 PII 資料做了什麼操作」——
# 底層仍然照樣記錄（保留完整稽核軌跡，需要時可直接查資料庫），但管理
# 日誌畫面只列出跟去識別化系統實際操作有關的紀錄，不要讓帳號進出的
# 雜訊淹沒真正想看的處理／匯出／設定變更紀錄。
ACCOUNT_EVENT_ACTIONS = {"中央 SSO 登入", "使用者登出"}


@app.get("/api/admin/audit-logs")
async def get_audit_logs(q: Optional[str] = None, admin: dict = Depends(require_admin)):
    logs = [
        entry for entry in audit_logger.get_logs(query=q)
        if entry.get("action") not in ACCOUNT_EVENT_ACTIONS
    ]

    # 把中央平台對這個系統做的操作（目前只有維護模式切換）併進同一份
    # 管理日誌，管理者不用另外登入中央平台就能看到「誰把系統停用了」。
    # 中央平台只會回傳這個系統「被操作」的事件，不含帳號權限異動這類
    # IAM 自己的管理範圍；label 是已經轉好的中文說明，不用再對照一次。
    query_lower = (q or "").lower()
    for entry in await fetch_central_audit_logs():
        created_at = entry.get("created_at")
        timestamp = (
            datetime.fromtimestamp(created_at, tz=timezone.utc).isoformat() if created_at else ""
        )
        username = entry.get("username") or ""
        action = entry.get("label") or entry.get("event") or ""
        detail = entry.get("detail") or ""
        if query_lower and query_lower not in username.lower() and query_lower not in action.lower():
            continue
        logs.append({
            "id": f"central-{created_at}-{action}",
            "timestamp": timestamp,
            "username": username,
            "role": "-",
            "action": action,
            "filename": "-",
            "row_count": 0,
            "model_used": "-",
            "status": "SUCCESS" if entry.get("success") else "FAILED",
            "details": detail,
        })

    logs.sort(key=lambda entry: entry.get("timestamp") or "", reverse=True)
    return {"logs": logs[:500]}


# ----------------- Frontend Static Files Mounting -----------------

frontend_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
if os.path.exists(frontend_path):
    app.mount("/static", StaticFiles(directory=frontend_path), name="static")

    # index.html／styles.css／app.js 三個檔案彼此的元素 ID、CSS class、函式
    # 名稱互相綁定，一起改版才會正確——沒有明確的 Cache-Control 時，瀏覽器
    # 的預設啟發式快取可能會在下次部署後只用到其中新舊混雜的版本（例如
    # 瀏覽器還在用重新整理前快取住的舊版 app.js，去存取新版 HTML 已經沒有
    # 的元素，就會炸出 TypeError）。no-cache 不是不快取，是「每次都先跟
    # 伺服器核對 ETag/Last-Modified 才能用快取」，一般重新整理（不用強制
    # 清快取）就能保證看到跟 index.html 同一版的 app.js／styles.css。
    NO_CACHE_HEADERS = {"Cache-Control": "no-cache"}

    @app.get("/")
    def serve_index():
        return FileResponse(os.path.join(frontend_path, "index.html"), headers=NO_CACHE_HEADERS)

    @app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon():
        return FileResponse(
            os.path.join(frontend_path, "favicon.ico"),
            media_type="image/x-icon",
            headers=NO_CACHE_HEADERS,
        )

    @app.get("/styles.css", include_in_schema=False)
    def serve_styles():
        return FileResponse(
            os.path.join(frontend_path, "styles.css"), media_type="text/css", headers=NO_CACHE_HEADERS
        )

    @app.get("/app.js", include_in_schema=False)
    def serve_script():
        return FileResponse(
            os.path.join(frontend_path, "app.js"),
            media_type="application/javascript",
            headers=NO_CACHE_HEADERS,
        )

    @app.get("/logo.png", include_in_schema=False)
    def serve_logo():
        return FileResponse(os.path.join(frontend_path, "logo.png"), media_type="image/png")
