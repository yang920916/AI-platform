import os
import json
import hmac
import httpx
import sqlite3
import uuid
import asyncio
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List, Tuple
from pydantic import BaseModel

from fastapi import FastAPI, Request, Response, HTTPException, Depends, status, UploadFile, File, Form
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware

if os.path.exists(".env"):
    with open(".env", "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                key, val = line.split("=", 1)
                os.environ[key.strip()] = val.strip()

PORT = int(os.getenv("PORT", "8090"))
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
DATABASE_PATH = os.getenv("DATABASE_PATH", "data/apikeys.db")

from .config import config
from .database import (
    init_db, verify_key, log_usage, generate_api_key, get_taiwan_now, get_taiwan_now_iso, TAIWAN_TZ,
    get_all_cluster_nodes, get_cluster_node, add_cluster_node, update_cluster_node, delete_cluster_node
)
from .whisper_service import (
    transcribe_audio, get_audio_models, unload_all_models, cleanup_idle_models,
    _slice_long_audio_sync, generate_srt, generate_vtt
)
from .priority_scheduler import global_scheduler, TaskCancelledException
from .cluster_manager import global_cluster_manager, CLUSTER_MODE, ENABLE_LOCAL_INFERENCE
from .session_auth import (
    ProtectedStaticFiles, current_user, forbidden_page, is_admin,
    require_admin as get_current_admin, verify_admin_or_api_key,
)
from . import auth_routes, routes_health, routes_queue_summary

init_db()

app = FastAPI(title="AI算力管理中心 5.2", version="5.2")

# 登入契約（/health、/login、/auth/callback、/logout…）與 /v2/tasks/summary。
# 一定要在下面 /v2/tasks/{task_id} 與 /v2/{path:path} 之前註冊，路由才會先比對到它們。
app.include_router(routes_health.router)
app.include_router(auth_routes.router)
app.include_router(routes_queue_summary.router)

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    svg_content = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#6d5bd0"/>'
        '<path d="M17 21h30v6H17zm0 16h30v6H17z" fill="white"/>'
        '</svg>'
    )
    return Response(content=svg_content, media_type="image/svg+xml")

# 瀏覽器端的管理介面與 API 同源，不需要 CORS；開放 "*" 只為了讓第三方網頁用
# Bearer API Key 呼叫 Gateway。因此不允許帶 cookie 的跨來源請求（allow_credentials
# 必須維持 False，否則管理者的 session cookie 會被其他網站的頁面借用）。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

static_dir = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(static_dir, exist_ok=True)

@app.on_event("startup")
async def startup_event():
    global_scheduler.start()
    global_cluster_manager.start_background_sync(interval_seconds=25)

@app.on_event("shutdown")
async def shutdown_event():
    await global_scheduler.stop()
    await global_cluster_manager.stop_background_sync()

def extract_priority(request: Request, default_priority: int = 10) -> int:
    """自 Header 或參數提取優先權數字 (數字越小越優先)"""
    header_val = request.headers.get("X-Priority") or request.headers.get("x-priority")
    if header_val:
        try:
            return int(header_val)
        except ValueError:
            pass
    return default_priority

class KeyCreateRequest(BaseModel):
    name: str
    expires_in_days: Optional[int] = None
    allowed_node_ids: Optional[str] = "*"
    store_payloads: bool = True

class KeyNodesUpdateRequest(BaseModel):
    allowed_node_ids: str

class KeySecurityPolicyUpdateRequest(BaseModel):
    security_policy: Any
    allowed_node_ids: Optional[str] = None

class KeyStatusUpdateRequest(BaseModel):
    is_active: bool

class TaskPriorityUpdateRequest(BaseModel):
    priority: int

class TaskSwapRequest(BaseModel):
    task_id_1: str
    task_id_2: str

class ClusterNodeCreateRequest(BaseModel):
    name: str
    base_url: str
    api_key: str
    max_concurrency: Optional[int] = None
    max_audio_concurrency: Optional[int] = None

class ClusterNodeUpdateRequest(BaseModel):
    name: str
    base_url: str
    api_key: Optional[str] = None
    is_active: bool = True
    max_concurrency: Optional[int] = None
    max_audio_concurrency: Optional[int] = None

class ClusterNodeTestRequest(BaseModel):
    base_url: str
    api_key: str

class ClusterNodeAutoRegisterRequest(BaseModel):
    name: str
    base_url: str
    api_key: str
    version: Optional[str] = None
    capabilities: Optional[List[str]] = None
    gpu_name: Optional[str] = None
    cpu_name: Optional[str] = None

@app.get("/", response_class=HTMLResponse)
async def serve_index(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if not is_admin(user):
        return forbidden_page()
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        # no-store：登出後按瀏覽器「上一頁」不能還原出管理畫面。
        return FileResponse(index_path, headers={"Cache-Control": "no-store"})
    return HTMLResponse("index.html not found", status_code=404)

@app.get("/v1/audio/models")
@app.get("/v2/audio/models")
@app.get("/api/audio/models")
async def list_audio_models():
    return {"models": get_audio_models()}

@app.get("/api/admin/keys")
async def list_keys(_ = Depends(get_current_admin)):
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM api_keys ORDER BY created_at DESC")
    keys = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return keys

@app.post("/api/admin/keys")
async def create_key(data: KeyCreateRequest, _ = Depends(get_current_admin)):
    key_id = str(uuid.uuid4())
    key_val = generate_api_key()
    now = get_taiwan_now()
    
    expires_at = None
    if data.expires_in_days:
        expires_at = (now + timedelta(days=data.expires_in_days)).isoformat()
        
    allowed_nodes = data.allowed_node_ids or "*"
    conn = sqlite3.connect(DATABASE_PATH)
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            INSERT INTO api_keys (id, key, name, is_active, store_payloads, created_at, expires_at, allowed_node_ids)
            VALUES (?, ?, ?, 1, ?, ?, ?, ?)
            """,
            (key_id, key_val, data.name, int(data.store_payloads), now.isoformat(), expires_at, allowed_nodes)
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        raise HTTPException(status_code=500, detail=f"無法建立 Key: {e}")
        
    conn.close()
    return {
        "id": key_id, 
        "key": key_val, 
        "name": data.name, 
        "is_active": 1, 
        "store_payloads": data.store_payloads,
        "created_at": now.isoformat(), 
        "expires_at": expires_at,
        "allowed_node_ids": allowed_nodes
    }

@app.put("/api/admin/keys/{key_id}/nodes")
async def update_key_allowed_nodes(key_id: str, data: KeyNodesUpdateRequest, _ = Depends(get_current_admin)):
    conn = sqlite3.connect(DATABASE_PATH)
    cursor = conn.cursor()
    cursor.execute("UPDATE api_keys SET allowed_node_ids = ? WHERE id = ?", (data.allowed_node_ids, key_id))
    affected = cursor.rowcount
    conn.commit()
    conn.close()
    if affected == 0:
        raise HTTPException(status_code=404, detail="找不到指定金鑰")
    return {"status": "ok", "message": "已更新金鑰節點指派權限"}

@app.put("/api/admin/keys/{key_id}/security-policy")
async def update_key_security_policy_api(key_id: str, data: KeySecurityPolicyUpdateRequest, _ = Depends(get_current_admin)):
    conn = sqlite3.connect(DATABASE_PATH)
    cursor = conn.cursor()
    policy_str = json.dumps(data.security_policy, ensure_ascii=False) if not isinstance(data.security_policy, str) else data.security_policy
    if data.allowed_node_ids is not None:
        cursor.execute("UPDATE api_keys SET security_policy = ?, allowed_node_ids = ? WHERE id = ?", (policy_str, data.allowed_node_ids, key_id))
    else:
        cursor.execute("UPDATE api_keys SET security_policy = ? WHERE id = ?", (policy_str, key_id))
    affected = cursor.rowcount
    conn.commit()
    conn.close()
    if affected == 0:
        raise HTTPException(status_code=404, detail="找不到指定金鑰")
    return {"status": "ok", "message": "已更新金鑰節點授權與機密分級矩陣"}

@app.put("/api/admin/keys/{key_id}/status")
async def update_key_status(key_id: str, data: KeyStatusUpdateRequest, _ = Depends(get_current_admin)):
    conn = sqlite3.connect(DATABASE_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE api_keys SET is_active = ? WHERE id = ?",
        (1 if data.is_active else 0, key_id)
    )
    conn.commit()
    conn.close()
    return {"status": "ok"}

@app.delete("/api/admin/keys/{key_id}")
async def delete_key(key_id: str, _ = Depends(get_current_admin)):
    conn = sqlite3.connect(DATABASE_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))
    conn.commit()
    conn.close()
    return {"status": "ok"}

@app.post("/api/admin/vram/flush")
async def flush_vram_api(_ = Depends(get_current_admin)):
    unloaded_count = unload_all_models()
    return {
        "status": "ok", 
        "message": f"成功自 VRAM 卸載 {unloaded_count} 個模型，並已執行顯存清理！"
    }

# ----------------- V2 任務隊列管理端點 (支援 Admin Cookie 或 API Key) -----------------
@app.get("/v2/tasks")
async def get_all_scheduler_tasks(_ = Depends(verify_admin_or_api_key)):
    return {"tasks": global_scheduler.list_all_tasks()}

@app.get("/v2/tasks/{task_id}")
async def get_task_status(task_id: str, _ = Depends(verify_admin_or_api_key)):
    info = global_scheduler.get_task_info(task_id)
    if not info:
        raise HTTPException(status_code=404, detail="找不到指定任務")
    return info

@app.put("/v2/tasks/{task_id}/priority")
async def update_task_priority_api(task_id: str, data: TaskPriorityUpdateRequest, _ = Depends(verify_admin_or_api_key)):
    success = global_scheduler.update_task_priority(task_id, data.priority)
    if not success:
        raise HTTPException(status_code=400, detail="找不到指定任務或任務已被處理，無法修改優先序")
    return {"status": "ok", "message": f"任務 '{task_id}' 優先序已成功更新為 {data.priority}", "task_id": task_id, "priority": data.priority}

@app.post("/v2/tasks/swap")
async def swap_task_priority_api(data: TaskSwapRequest, _ = Depends(verify_admin_or_api_key)):
    success = global_scheduler.swap_task_priority(data.task_id_1, data.task_id_2)
    if not success:
        raise HTTPException(status_code=400, detail="對調失敗：任務不存在或已開始執行，無法對調優先序")
    return {"status": "ok", "message": f"任務 '{data.task_id_1}' 與 '{data.task_id_2}' 的優先序已成功對調"}

@app.post("/v2/tasks/{task_id}/cancel")
@app.delete("/v2/tasks/{task_id}")
async def cancel_task_api(task_id: str, _ = Depends(verify_admin_or_api_key)):
    success = global_scheduler.cancel_task(task_id)
    if not success:
        raise HTTPException(status_code=400, detail="任務不存在或已被處理完畢，無法取消")
    return {"status": "ok", "message": f"任務 '{task_id}' 已成功被取消", "task_id": task_id}

# ----------------- 分散式算力叢集管理端點 (Cluster Node Management) -----------------
@app.get("/api/admin/cluster/nodes")
async def get_cluster_nodes_api(_ = Depends(get_current_admin)):
    return {"nodes": global_cluster_manager.list_nodes_summary()}

@app.post("/api/admin/cluster/nodes")
async def add_cluster_node_api(data: ClusterNodeCreateRequest, _ = Depends(get_current_admin)):
    is_gb10 = "GB10" in data.name.upper()
    default_conc = data.max_concurrency or (2 if is_gb10 else 1)
    default_audio_conc = data.max_audio_concurrency or (4 if is_gb10 else 2)
    node = add_cluster_node(
        data.name,
        data.base_url,
        data.api_key,
        max_concurrency=default_conc,
        max_audio_concurrency=default_audio_conc
    )
    global_cluster_manager.nodes_cache[node["id"]] = {
        **node,
        "discovered_models": [],
        "is_local": False
    }
    asyncio.create_task(global_cluster_manager.ping_remote_node(node))
    return {"status": "ok", "node": node}

@app.put("/api/admin/cluster/nodes/{node_id}")
async def update_cluster_node_api(node_id: str, data: ClusterNodeUpdateRequest, _ = Depends(get_current_admin)):
    success = update_cluster_node(
        node_id,
        data.name,
        data.base_url,
        data.api_key,
        1 if data.is_active else 0,
        max_concurrency=data.max_concurrency,
        max_audio_concurrency=data.max_audio_concurrency
    )
    if not success:
        raise HTTPException(status_code=404, detail="找不到指定節點")
    node = get_cluster_node(node_id)
    prev_cache = global_cluster_manager.nodes_cache.get(node_id, {})
    global_cluster_manager.nodes_cache[node_id] = {
        **prev_cache,
        **node,
        "is_local": False
    }
    if data.is_active:
        asyncio.create_task(global_cluster_manager.ping_remote_node(node))
    return {"status": "ok", "node": node}

@app.delete("/api/admin/cluster/nodes/{node_id}")
async def delete_cluster_node_api(node_id: str, _ = Depends(get_current_admin)):
    success = delete_cluster_node(node_id)
    if not success:
        raise HTTPException(status_code=404, detail="找不到指定節點")
    global_cluster_manager.nodes_cache.pop(node_id, None)
    return {"status": "ok", "message": f"節點 '{node_id}' 已成功刪除"}

@app.post("/api/admin/cluster/nodes/test")
async def test_cluster_node_api(data: ClusterNodeTestRequest, _ = Depends(get_current_admin)):
    temp_node = {"id": "test", "name": "測試連線", "base_url": data.base_url, "api_key": data.api_key}
    result = await global_cluster_manager.ping_remote_node(temp_node)
    return result

@app.post("/api/admin/cluster/sync-all")
async def sync_all_cluster_nodes_api(_ = Depends(get_current_admin)):
    await global_cluster_manager.sync_all_nodes()
    return {"status": "ok", "nodes": global_cluster_manager.list_nodes_summary()}

@app.post("/api/admin/cluster/nodes/{node_id}/sync")
async def sync_single_node_api(node_id: str, _ = Depends(get_current_admin)):
    if node_id == "local":
        await global_cluster_manager.sync_local_models()
        return {"status": "ok", "node": global_cluster_manager.get_local_node_info()}
    node = get_cluster_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="找不到指定節點")
    result = await global_cluster_manager.ping_remote_node(node)
    return {"status": "ok", "node": result}

@app.post("/api/admin/cluster/nodes/auto-register")
async def auto_register_cluster_node_api(data: ClusterNodeAutoRegisterRequest, request: Request):
    """供極簡客體代理 (Worker Agent) 啟動時自動向母體報到註冊"""
    # 這支沒有管理者 session（客體是機器），原本完全不驗證，任何人都能登記一個節點
    # 並收到之後派發的請求內容。設定 CLUSTER_REGISTER_TOKEN 後，客體必須在
    # X-Register-Token 標頭帶同一個值（見 worker/worker_agent.py）；沒設定時維持舊行為。
    if config.cluster_register_token:
        provided = request.headers.get("X-Register-Token", "")
        if not hmac.compare_digest(provided.encode(), config.cluster_register_token.encode()):
            raise HTTPException(status_code=401, detail="客體報到憑證無效")
    from urllib.parse import urlparse
    target_url = data.base_url.rstrip("/")
    parsed = urlparse(target_url)
    client_ip = request.client.host if request.client else None

    # 若客體傳來 127.0.0.1 / 0.0.0.0 / localhost / auto 或 Docker 內部橋接網段 (172.x)，自動使用來源連線真實內網 IP 取代
    if client_ip and client_ip not in ("127.0.0.1", "::1", "localhost"):
        host_str = str(parsed.hostname or "")
        if host_str in ("127.0.0.1", "0.0.0.0", "localhost", "auto", "") or (host_str.startswith("172.") and not client_ip.startswith("172.")):
            port = parsed.port or 8090
            scheme = parsed.scheme or "http"
            target_url = f"{scheme}://{client_ip}:{port}"

    nodes = get_all_cluster_nodes()
    matched_node = None
    for n in nodes:
        if n["base_url"].rstrip("/") == target_url:
            matched_node = n
            break

    node_version = data.version or "4.0-worker"
    node_caps = data.capabilities or []
    caps_json = json.dumps(node_caps, ensure_ascii=False)

    if matched_node:
        node_name = data.name.strip() if data.name and data.name.strip() else matched_node.get("name", "Worker")
        update_cluster_node(
            matched_node["id"], 
            node_name, 
            target_url, 
            data.api_key, 
            1,
            worker_version=node_version,
            capabilities=caps_json,
            cpu_name=data.cpu_name
        )
        node = get_cluster_node(matched_node["id"])
    else:
        node = add_cluster_node(
            data.name, 
            target_url, 
            data.api_key,
            worker_version=node_version,
            capabilities=caps_json,
            cpu_name=data.cpu_name or ""
        )

    prev_cache = global_cluster_manager.nodes_cache.get(node["id"], {})
    global_cluster_manager.nodes_cache[node["id"]] = {
        **prev_cache,
        **node,
        "worker_version": node_version,
        "capabilities": node_caps,
        "cpu_name": data.cpu_name or node.get("cpu_name", ""),
        "is_local": False
    }
    asyncio.create_task(global_cluster_manager.ping_remote_node(node))
    return {"status": "ok", "message": f"節點 '{node['name']}' ({target_url}) 自動註冊成功 (版本: {node_version})", "node": node}

@app.get("/api/admin/stats")
async def get_stats(_ = Depends(get_current_admin)):
    conn = sqlite3.connect(DATABASE_PATH)
    cursor = conn.cursor()
    
    cursor.execute("SELECT COUNT(*) FROM api_keys")
    total_keys = cursor.fetchone()[0]
    
    cursor.execute("SELECT COUNT(*) FROM api_keys WHERE is_active = 1")
    active_keys = cursor.fetchone()[0]
    
    cursor.execute("SELECT COUNT(*) FROM usage_logs")
    total_requests = cursor.fetchone()[0]
    
    cursor.execute("SELECT SUM(prompt_tokens + completion_tokens) FROM usage_logs")
    total_tokens = cursor.fetchone()[0] or 0
    
    cursor.execute("SELECT COUNT(*) FROM usage_logs WHERE endpoint NOT LIKE '%/v1/audio%' AND endpoint NOT LIKE '%/v2/audio%'")
    llm_requests = cursor.fetchone()[0]
    
    cursor.execute("SELECT SUM(prompt_tokens + completion_tokens) FROM usage_logs WHERE endpoint NOT LIKE '%/v1/audio%' AND endpoint NOT LIKE '%/v2/audio%'")
    llm_tokens = cursor.fetchone()[0] or 0
    
    cursor.execute(
        "SELECT model, COUNT(*) as cnt FROM usage_logs WHERE endpoint NOT LIKE '%/v1/audio%' AND endpoint NOT LIKE '%/v2/audio%' AND model IS NOT NULL GROUP BY model ORDER BY cnt DESC LIMIT 5"
    )
    popular_llm_models = [{"model": r[0], "count": r[1]} for r in cursor.fetchall()]
    
    cursor.execute("SELECT COUNT(*) FROM usage_logs WHERE endpoint LIKE '%/v1/audio%' OR endpoint LIKE '%/v2/audio%'")
    audio_requests = cursor.fetchone()[0]
    
    cursor.execute("SELECT SUM(completion_tokens) FROM usage_logs WHERE endpoint LIKE '%/v1/audio%' OR endpoint LIKE '%/v2/audio%'")
    audio_characters = cursor.fetchone()[0] or 0
    
    cursor.execute(
        "SELECT model, COUNT(*) as cnt FROM usage_logs WHERE endpoint LIKE '%/v1/audio%' OR endpoint LIKE '%/v2/audio%' AND model IS NOT NULL GROUP BY model ORDER BY cnt DESC LIMIT 5"
    )
    popular_audio_models = [{"model": r[0], "count": r[1]} for r in cursor.fetchall()]

    local_ollama_online = False
    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=True) as client:
            res = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            if res.status_code == 200:
                local_ollama_online = True
            else:
                res_root = await client.get(f"{OLLAMA_BASE_URL}/")
                if res_root.status_code == 200:
                    local_ollama_online = True
    except Exception:
        pass

    # 檢查叢集客體節點是否有在線的 Ollama 算力
    cursor.execute("SELECT id, name, status, discovered_models FROM cluster_nodes WHERE is_active = 1")
    cluster_nodes_db = cursor.fetchall()
    online_workers_count = 0
    cluster_ollama_online = False
    for c_id, c_name, c_status, c_models_json in cluster_nodes_db:
        if c_status == "online":
            online_workers_count += 1
            if c_models_json:
                try:
                    c_models = json.loads(c_models_json)
                    if any(not str(m).startswith("whisper") and not str(m).startswith("breeze") for m in c_models):
                        cluster_ollama_online = True
                except Exception:
                    pass

    # 若本地有 Ollama，或叢集有在線之客體節點，則判定整體 ollama_online 為 True
    ollama_online = local_ollama_online or cluster_ollama_online

    gpu_available = False
    gpu_name = None
    try:
        import torch
        gpu_available = torch.cuda.is_available()
        if gpu_available:
            gpu_name = torch.cuda.get_device_name(0)
    except Exception:
        pass

    conn.close()
    return {
        "total_keys": total_keys,
        "active_keys": active_keys,
        "total_requests": total_requests,
        "total_tokens": total_tokens,
        "ollama_online": ollama_online,
        "local_ollama_online": local_ollama_online,
        "cluster_ollama_online": cluster_ollama_online,
        "online_workers_count": online_workers_count,
        "enable_local_inference": ENABLE_LOCAL_INFERENCE,
        "gpu_available": gpu_available,
        "gpu_name": gpu_name,
        "llm": {
            "requests": llm_requests,
            "tokens": llm_tokens,
            "popular_models": popular_llm_models
        },
        "audio": {
            "requests": audio_requests,
            "characters": audio_characters,
            "popular_models": popular_audio_models
        }
    }

@app.get("/api/admin/logs")
async def get_logs(category: Optional[str] = None, _ = Depends(get_current_admin)):
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    query = """
        SELECT u.id, u.key_id, u.model, u.endpoint, u.prompt_tokens, u.completion_tokens, 
               u.duration_ms, u.status_code, u.timestamp, u.request_content, u.response_content,
               k.name as key_name,
               COALESCE(k.store_payloads, 1) as store_payloads
        FROM usage_logs u
        LEFT JOIN api_keys k ON u.key_id = k.id 
    """
    
    if category == "ollama":
        query += " WHERE u.endpoint NOT LIKE '%/v1/audio%' AND u.endpoint NOT LIKE '%/v2/audio%'"
    elif category == "whisper":
        query += " WHERE u.endpoint LIKE '%/v1/audio%' OR u.endpoint LIKE '%/v2/audio%'"
        
    query += " ORDER BY u.timestamp DESC LIMIT 100"
    
    cursor.execute(query)
    logs = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return logs

@app.get("/api/admin/logs/{log_id}/full")
async def get_full_log_payload(log_id: str, _ = Depends(get_current_admin)):
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute("SELECT * FROM usage_logs WHERE id = ?", (log_id,))
    row = cursor.fetchone()
    store_payloads = 1  # 金鑰已刪除時查不到設定，維持原本的顯示
    if row:
        cursor.execute("SELECT store_payloads FROM api_keys WHERE id = ?", (row["key_id"],))
        key_row = cursor.fetchone()
        if key_row is not None:
            store_payloads = key_row[0]
    conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="找不到該筆日誌")

    log = dict(row)
    req_content = log.get("request_content") or ""
    resp_content = log.get("response_content") or ""
    
    from .database import PAYLOAD_DIR
    req_file_path = os.path.join(PAYLOAD_DIR, f"{log_id}_req.txt")
    if os.path.exists(req_file_path):
        with open(req_file_path, "r", encoding="utf-8", errors="ignore") as f:
            req_content = f.read()
            
    resp_file_path = os.path.join(PAYLOAD_DIR, f"{log_id}_resp.txt")
    if os.path.exists(resp_file_path):
        with open(resp_file_path, "r", encoding="utf-8", errors="ignore") as f:
            resp_content = f.read()
            
    return {
        "id": log_id,
        "request_content": req_content,
        "response_content": resp_content,
        "store_payloads": store_payloads,
        "prompt_tokens": log.get("prompt_tokens", 0),
        "completion_tokens": log.get("completion_tokens", 0)
    }

@app.get("/api/admin/logs/stream")
async def stream_logs_api(request: Request, _ = Depends(get_current_admin)):
    """向管理員 WebUI 提供即時 API 流量資料串流 (SSE)"""
    from .log_broadcaster import global_log_broadcaster
    queue = await global_log_broadcaster.subscribe()

    async def _sse_generator():
        try:
            yield "event: connected\ndata: {\"status\": \"connected\"}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    log_item = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(log_item, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            await global_log_broadcaster.unsubscribe(queue)

    return StreamingResponse(
        _sse_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )

async def execute_audio_transcription_handler(
    file_bytes: bytes,
    filename: str,
    model: Optional[str],
    language: Optional[str],
    prompt: Optional[str],
    response_format: Optional[str],
    key_info: dict,
    endpoint: str,
    task_id: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None,
    yield_callback: Optional[Any] = None,
    progress_callback: Optional[Any] = None
):
    start_time = get_taiwan_now()
    file_size_kb = round(len(file_bytes) / 1024, 1)
    
    req_summary = f"[Audio File] {filename} ({file_size_kb} KB), model='{model}'"
    if language:
        req_summary += f", language='{language}'"
    if prompt:
        req_summary += f", prompt='{prompt}'"
    if task_id:
        req_summary = f"[Task ID: {task_id}] " + req_summary
        
    try:
        result = await transcribe_audio(
            file_bytes=file_bytes,
            filename=filename,
            model_name=model,
            language=language,
            prompt=prompt,
            response_format=response_format,
            task_id=task_id,
            cancel_event=cancel_event,
            yield_callback=yield_callback,
            progress_callback=progress_callback
        )
        
        duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
        resp_text = result if isinstance(result, str) else (result.get("text", "") if isinstance(result, dict) else str(result))
        char_tokens = len(resp_text)
        
        log_usage(
            key_id=key_info["id"],
            endpoint=endpoint,
            model=model or "whisper-1",
            prompt_tokens=0,
            completion_tokens=char_tokens,
            duration_ms=duration_ms,
            status_code=200,
            request_content=req_summary,
            response_content=resp_text
        )
        
        if response_format in ["text", "srt", "vtt"]:
            media_type = "text/plain"
            if response_format == "srt":
                media_type = "application/x-subrip"
            elif response_format == "vtt":
                media_type = "text/vtt"
            return Response(content=result, media_type=media_type)
        return result
        
    except TaskCancelledException as ce:
        duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
        log_usage(
            key_id=key_info["id"],
            endpoint=endpoint,
            model=model or "whisper-1",
            prompt_tokens=0,
            completion_tokens=0,
            duration_ms=duration_ms,
            status_code=499,
            request_content=req_summary,
            response_content="Task Cancelled By Client"
        )
        raise HTTPException(status_code=499, detail="任務已被 Client 取消")
    except Exception as e:
        duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
        log_usage(
            key_id=key_info["id"],
            endpoint=endpoint,
            model=model or "whisper-1",
            prompt_tokens=0,
            completion_tokens=0,
            duration_ms=duration_ms,
            status_code=500,
            request_content=req_summary,
            response_content=f"Error: {str(e)}"
        )
        raise HTTPException(status_code=500, detail=f"Whisper 音訊轉譯失敗: {str(e)}")

async def execute_remote_audio_handler(
    target_node: dict,
    file_bytes: bytes,
    filename: str,
    model: Optional[str],
    language: Optional[str],
    prompt: Optional[str],
    response_format: Optional[str],
    priority: int,
    key_info: dict,
    endpoint: str,
    task_id: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None,
    yield_callback: Optional[Any] = None,
    progress_callback: Optional[Any] = None
):
    import tempfile, shutil, time as _time
    start_time = get_taiwan_now()
    worker_url = f"{target_node['base_url'].rstrip('/')}/v2/audio/transcriptions"
    headers = {
        "Authorization": f"Bearer {target_node['api_key']}",
        "X-Priority": str(priority)
    }

    file_size_kb = round(len(file_bytes) / 1024, 1)
    req_summary = f"[Audio File] {filename} ({file_size_kb} KB), model='{model}' -> 派發至客體: {target_node['name']}"
    fmt = (response_format or "json").lower().strip()

    suffix = os.path.splitext(filename or "audio.wav")[1] or ".wav"
    tmp_path = None
    chunk_dir = None

    try:
        # 由母機統一檢查是否為超過 3 分鐘之長音檔；若是則由母機切分為 180 秒微切片並逐片派工給子機，由母機統一控管插隊與進度！
        slice_seconds = 180
        chunk_paths = []
        if len(file_bytes) >= 3.5 * 1024 * 1024:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(file_bytes)
                tmp_path = tmp.name
            chunk_paths, chunk_dir = await asyncio.to_thread(_slice_long_audio_sync, tmp_path, slice_seconds)

        is_multi_chunk = len(chunk_paths) > 1

        async with httpx.AsyncClient(timeout=1800.0, verify=False) as client:
            if not is_multi_chunk:
                # 單一短音檔（或母機無 ffmpeg 時）：啟動平滑進度預估計時器並轉發至客體
                est_total_sec = max(4.0, min(180.0, (file_size_kb / 160.0)))
                ticker_done = asyncio.Event()

                async def _smooth_progress_ticker():
                    t0 = _time.time()
                    while not ticker_done.is_set():
                        await asyncio.sleep(0.8)
                        if ticker_done.is_set():
                            break
                        elapsed = _time.time() - t0
                        ratio = min(0.88, elapsed / est_total_sec)
                        pct = int(12 + ratio * 80)
                        rem = max(1, int(round(est_total_sec - elapsed)))
                        if progress_callback:
                            try:
                                progress_callback(
                                    pct=pct,
                                    msg=f"於 {target_node['name']} 語音推論中...",
                                    eta=rem
                                )
                            except Exception:
                                pass

                ticker_task = asyncio.create_task(_smooth_progress_ticker())
                try:
                    files = {"file": (filename, file_bytes, "audio/mpeg")}
                    data = {
                        "model": model or "breeze-asr-26",
                        "priority": str(priority),
                        "response_format": response_format or "json"
                    }
                    if language:
                        data["language"] = language
                    if prompt:
                        data["prompt"] = prompt

                    res = await client.post(worker_url, headers=headers, files=files, data=data)
                finally:
                    ticker_done.set()
                    ticker_task.cancel()

                duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
                resp_str = res.text

                log_usage(
                    key_id=key_info["id"],
                    endpoint=endpoint,
                    model=f"{model or 'breeze-asr-26'} [{target_node['name']}]",
                    prompt_tokens=0,
                    completion_tokens=len(resp_str),
                    duration_ms=duration_ms,
                    status_code=res.status_code,
                    request_content=req_summary,
                    response_content=resp_str
                )

                if res.status_code >= 400:
                    try:
                        err_json = res.json()
                        err_detail = err_json.get("detail", res.text)
                    except Exception:
                        err_detail = res.text or f"客體回傳錯誤碼 {res.status_code}"
                    raise HTTPException(status_code=res.status_code, detail=f"客體節點 '{target_node['name']}' 轉譯失敗: {err_detail}")

                if fmt in ["text", "srt", "vtt"]:
                    media_type = "text/plain"
                    if fmt == "srt":
                        media_type = "application/x-subrip"
                    elif fmt == "vtt":
                        media_type = "text/vtt"
                    return Response(content=res.content, status_code=res.status_code, media_type=media_type)
                return Response(content=res.content, status_code=res.status_code, media_type="application/json")

            else:
                # 多切片長音檔：由母機逐片派送至客體，每片間隙由母機檢查是否需要讓位給高優先權任務 (Master-Orchestrated Preemption)
                total_chunks = len(chunk_paths)
                all_texts = []
                formatted_segments = []
                detected_lang = language or "zh"
                total_duration = 0.0
                seg_counter = 0
                t_chunks_start = _time.time()

                for chunk_idx, c_path in enumerate(chunk_paths):
                    if cancel_event and cancel_event.is_set():
                        raise TaskCancelledException("任務在中斷點已被 Client 成功取消")

                    if chunk_idx > 0 and yield_callback is not None:
                        await yield_callback()

                    if progress_callback:
                        pct = int(10 + (chunk_idx / total_chunks) * 85)
                        eta_val = None
                        if chunk_idx > 0:
                            elapsed = _time.time() - t_chunks_start
                            avg_per_chunk = elapsed / chunk_idx
                            eta_val = int(round(avg_per_chunk * (total_chunks - chunk_idx)))
                        progress_callback(
                            pct=pct,
                            msg=f"於 {target_node['name']} 切片推論中 ({chunk_idx + 1}/{total_chunks})",
                            eta=eta_val
                        )

                    with open(c_path, "rb") as cf:
                        c_bytes = cf.read()

                    files = {"file": (f"chunk_{chunk_idx:04d}.wav", c_bytes, "audio/wav")}
                    data = {
                        "model": model or "breeze-asr-26",
                        "priority": str(priority),
                        "response_format": "verbose_json"
                    }
                    if language:
                        data["language"] = language
                    if prompt:
                        data["prompt"] = prompt

                    res = await client.post(worker_url, headers=headers, files=files, data=data)
                    if res.status_code >= 400:
                        raise Exception(f"切片 {chunk_idx+1}/{total_chunks} 轉譯失敗 (HTTP {res.status_code}): {res.text[:200]}")

                    c_json = res.json()
                    c_text = (c_json.get("text") or "").strip()
                    if c_text:
                        all_texts.append(c_text)
                    if c_json.get("language"):
                        detected_lang = c_json["language"]

                    time_offset = chunk_idx * float(slice_seconds)
                    c_segs = c_json.get("segments") or []
                    for seg in c_segs:
                        formatted_segments.append({
                            "id": seg_counter,
                            "start": round(float(seg.get("start", 0.0)) + time_offset, 2),
                            "end": round(float(seg.get("end", 0.0)) + time_offset, 2),
                            "text": seg.get("text", "")
                        })
                        seg_counter += 1

                    c_dur = float(c_json.get("duration") or slice_seconds)
                    total_duration = round(time_offset + c_dur, 2)

                    if progress_callback:
                        done_chunks = chunk_idx + 1
                        pct = int(10 + (done_chunks / total_chunks) * 86)
                        elapsed = _time.time() - t_chunks_start
                        avg_per_chunk = elapsed / done_chunks
                        eta_val = int(round(avg_per_chunk * (total_chunks - done_chunks)))
                        progress_callback(
                            pct=pct,
                            msg=f"於 {target_node['name']} 已完成切片 {done_chunks}/{total_chunks}",
                            dur=total_duration,
                            eta=eta_val
                        )

                full_text = " ".join(all_texts).strip()
                duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)

                log_usage(
                    key_id=key_info["id"],
                    endpoint=endpoint,
                    model=f"{model or 'breeze-asr-26'} [{target_node['name']}]",
                    prompt_tokens=0,
                    completion_tokens=len(full_text),
                    duration_ms=duration_ms,
                    status_code=200,
                    request_content=req_summary + f" (母機微切片: {total_chunks} 片)",
                    response_content=full_text
                )

                if fmt == "text":
                    return Response(content=full_text, media_type="text/plain")
                elif fmt == "srt":
                    return Response(content=generate_srt(formatted_segments), media_type="application/x-subrip")
                elif fmt == "vtt":
                    return Response(content=generate_vtt(formatted_segments), media_type="text/vtt")
                elif fmt == "verbose_json":
                    return {
                        "task": "transcribe",
                        "language": detected_lang,
                        "duration": total_duration,
                        "text": full_text,
                        "segments": formatted_segments
                    }
                else:
                    return {
                        "text": full_text,
                        "language": detected_lang,
                        "duration": total_duration,
                        "model": model or "breeze-asr-26"
                    }

    except TaskCancelledException:
        duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
        log_usage(
            key_id=key_info["id"],
            endpoint=endpoint,
            model=f"{model or 'breeze-asr-26'} [{target_node['name']}]",
            prompt_tokens=0,
            completion_tokens=0,
            duration_ms=duration_ms,
            status_code=499,
            request_content=req_summary,
            response_content="Task Cancelled By Client"
        )
        raise HTTPException(status_code=499, detail="任務已被 Client 取消")
    except Exception as e:
        duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
        log_usage(
            key_id=key_info["id"],
            endpoint=endpoint,
            model=f"{model or 'breeze-asr-26'} [{target_node['name']}]",
            prompt_tokens=0,
            completion_tokens=0,
            duration_ms=duration_ms,
            status_code=502,
            request_content=req_summary,
            response_content=f"Error forwarding audio to {target_node['name']}: {str(e)}"
        )
        raise HTTPException(status_code=502, detail=f"客體算力節點轉發音訊失敗 ({target_node['name']}): {str(e)}")
    finally:
        if chunk_dir and os.path.exists(chunk_dir):
            shutil.rmtree(chunk_dir, ignore_errors=True)
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass

async def execute_unified_audio_handler(
    initial_node: dict,
    file_bytes: bytes,
    filename: str,
    model: Optional[str],
    language: Optional[str],
    prompt: Optional[str],
    response_format: Optional[str],
    priority: int,
    key_info: dict,
    endpoint: str,
    task_id: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None,
    yield_callback: Optional[Any] = None,
    progress_callback: Optional[Any] = None,
    _selected_node: Optional[dict] = None
):
    target_node = _selected_node or initial_node
    if target_node.get("is_local") or target_node["id"] == "local":
        return await execute_audio_transcription_handler(
            file_bytes=file_bytes,
            filename=filename,
            model=model,
            language=language,
            prompt=prompt,
            response_format=response_format,
            key_info=key_info,
            endpoint=endpoint,
            task_id=task_id,
            cancel_event=cancel_event,
            yield_callback=yield_callback,
            progress_callback=progress_callback
        )
    else:
        return await execute_remote_audio_handler(
            target_node=target_node,
            file_bytes=file_bytes,
            filename=filename,
            model=model,
            language=language,
            prompt=prompt,
            response_format=response_format,
            priority=priority,
            key_info=key_info,
            endpoint=endpoint,
            task_id=task_id,
            cancel_event=cancel_event,
            yield_callback=yield_callback,
            progress_callback=progress_callback
        )

def _format_target_desc(target_node_id: Optional[str], initial_node: dict) -> str:
    node_name = initial_node.get("name", initial_node.get("id", "Local"))
    if target_node_id and target_node_id.lower() != "auto":
        return f"指定鎖定: {node_name}"
    return f"自動調度 (首選: {node_name})"

# ----------------- 音訊轉譯 API (V1 與 V2) -----------------
@app.post("/v1/audio/transcriptions")
async def whisper_transcription_v1(
    request: Request,
    file: UploadFile = File(...),
    model: Optional[str] = Form("whisper-1"),
    language: Optional[str] = Form(None),
    prompt: Optional[str] = Form(None),
    response_format: Optional[str] = Form("json"),
    audio_duration: Optional[float] = Form(None),
    client_task_id: Optional[str] = Form(None)
):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少有效的 Authorization: Bearer <API_KEY> 金鑰")
    key_info = verify_key(auth_header.split(" ")[1])
    if not key_info:
        raise HTTPException(status_code=401, detail="無效或已被停用的 API 金鑰")

    target_node_id = request.headers.get("X-Target-Node-Id")
    hdr_sec = request.headers.get("X-Security-Level")
    security_level = int(hdr_sec) if hdr_sec and hdr_sec.isdigit() else None

    if target_node_id and target_node_id.strip() and target_node_id.strip().lower() != "auto":
        specified_node = global_cluster_manager.get_node(target_node_id.strip())
        if specified_node and not global_cluster_manager.node_supports_task(specified_node, "audio"):
            raise HTTPException(
                status_code=400,
                detail=f"指定節點 '{specified_node.get('name', target_node_id)}' 僅支援語言模型 (LLM)，未安裝 Whisper/Breeze 語音轉譯模組。請改選 'Local Master (母機)'、'GB10' 或選擇『自動智慧調度』！"
            )

    target_node = global_cluster_manager.select_best_node(
        model_name=model,
        task_type="audio",
        allowed_node_ids=key_info.get("allowed_node_ids", "*"),
        target_node_id=target_node_id,
        security_level=security_level,
        key_info=key_info
    )
    if not target_node:
        raise HTTPException(status_code=503, detail="目前無可用算力節點可處置此語音請求 (或您的 API Key 無權存取相應節點)")

    file_bytes = await file.read()
    is_auto_select = not target_node_id or target_node_id.lower() == "auto"

    def _audio_node_selector(only_available_slot: bool = False):
        return global_cluster_manager.select_best_node(
            model_name=model,
            task_type="audio",
            allowed_node_ids=key_info.get("allowed_node_ids", "*"),
            target_node_id=target_node_id,
            security_level=security_level,
            key_info=key_info,
            only_available_slot=only_available_slot
        )

    return await global_scheduler.submit_task(
        999,
        "audio",
        "/v1/audio/transcriptions",
        execute_unified_audio_handler,
        target_node,
        file_bytes,
        file.filename,
        model,
        language,
        prompt,
        response_format,
        999,
        key_info,
        "/v1/audio/transcriptions",
        _target_node_id="auto" if is_auto_select else target_node["id"],
        _node_selector=_audio_node_selector if is_auto_select else None,
        _key_name=key_info.get("name", "未知金鑰"),
        _security_level=security_level or 5,
        _model_name=model or "whisper-1",
        _target_desc=_format_target_desc(target_node_id, target_node),
        _audio_duration_sec=audio_duration,
        _custom_task_id=client_task_id or request.headers.get("X-Client-Task-Id")
    )

@app.post("/v2/audio/transcriptions")
async def whisper_transcription_v2(
    request: Request,
    file: UploadFile = File(...),
    model: Optional[str] = Form("breeze-asr-26"),
    language: Optional[str] = Form(None),
    prompt: Optional[str] = Form(None),
    response_format: Optional[str] = Form("json"),
    priority: Optional[int] = Form(None),
    target_node_id: Optional[str] = Form(None),
    security_level: Optional[int] = Form(None),
    audio_duration: Optional[float] = Form(None),
    client_task_id: Optional[str] = Form(None)
):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少有效的 Authorization: Bearer <API_KEY> 金鑰")
    key_info = verify_key(auth_header.split(" ")[1])
    if not key_info:
        raise HTTPException(status_code=401, detail="無效或已被停用的 API 金鑰")

    eff_priority = 10
    if priority is not None:
        try:
            eff_priority = int(priority)
        except (ValueError, TypeError):
            eff_priority = 10
    else:
        eff_priority = extract_priority(request, default_priority=10)

    eff_target_node_id = target_node_id or request.headers.get("X-Target-Node-Id")
    hdr_sec = request.headers.get("X-Security-Level")
    eff_security_level = security_level if security_level is not None else (int(hdr_sec) if hdr_sec and hdr_sec.isdigit() else None)

    if eff_target_node_id and eff_target_node_id.strip() and eff_target_node_id.strip().lower() != "auto":
        specified_node = global_cluster_manager.get_node(eff_target_node_id.strip())
        if specified_node and not global_cluster_manager.node_supports_task(specified_node, "audio"):
            raise HTTPException(
                status_code=400,
                detail=f"指定節點 '{specified_node.get('name', eff_target_node_id)}' 僅支援語言模型 (LLM)，未安裝 Whisper/Breeze 語音轉譯模組。請改選 'Local Master (母機)'、'GB10' 或選擇『自動智慧調度』！"
            )

    target_node = global_cluster_manager.select_best_node(
        model_name=model,
        task_type="audio",
        allowed_node_ids=key_info.get("allowed_node_ids", "*"),
        target_node_id=eff_target_node_id,
        security_level=eff_security_level,
        key_info=key_info
    )
    if not target_node:
        raise HTTPException(status_code=503, detail="目前無可用算力節點可處置此語音請求 (或您的 API Key 無權存取相應節點)")

    file_bytes = await file.read()
    is_auto_select = not eff_target_node_id or eff_target_node_id.lower() == "auto"

    def _audio_node_selector(only_available_slot: bool = False):
        return global_cluster_manager.select_best_node(
            model_name=model,
            task_type="audio",
            allowed_node_ids=key_info.get("allowed_node_ids", "*"),
            target_node_id=eff_target_node_id,
            security_level=eff_security_level,
            key_info=key_info,
            only_available_slot=only_available_slot
        )

    return await global_scheduler.submit_task(
        eff_priority,
        "audio",
        "/v2/audio/transcriptions",
        execute_unified_audio_handler,
        target_node,
        file_bytes,
        file.filename,
        model,
        language,
        prompt,
        response_format,
        eff_priority,
        key_info,
        "/v2/audio/transcriptions",
        _target_node_id="auto" if is_auto_select else target_node["id"],
        _node_selector=_audio_node_selector if is_auto_select else None,
        _key_name=key_info.get("name", "未知金鑰"),
        _security_level=eff_security_level or 5,
        _model_name=model or "breeze-asr-26",
        _target_desc=_format_target_desc(eff_target_node_id, target_node),
        _audio_duration_sec=audio_duration,
        _custom_task_id=client_task_id or request.headers.get("X-Client-Task-Id")
    )

def _with_node(model: Optional[str], node_name: Optional[str]) -> str:
    """日誌的「模型」欄附上實際執行的電腦名稱（例如「qwen3:14b [GPU-Node-GB10]」），管理者才看得出這次是哪一台跑的。
    所有日誌路徑（串流、非串流、母機本機、遠端節點、錯誤）都要用它，不能各自拼字串：串流結束時模型名稱會被回應裡的
    model 欄位覆蓋，先拼好的名稱就會被洗掉。"""
    base = model or "llm"
    return f"{base} [{node_name}]" if node_name else base


async def stream_proxy_generator(
    response: httpx.Response,
    key_id: str,
    endpoint: str,
    req_model: str,
    start_time: datetime,
    req_content_str: str,
    cancel_event: Optional[asyncio.Event] = None,
    node_name: Optional[str] = None
):
    prompt_tokens = 0
    completion_tokens = 0
    resp_model = req_model
    buffer = ""
    collected_response_text = ""
    
    try:
        async for chunk in response.aiter_bytes():
            if cancel_event and cancel_event.is_set():
                await response.aclose()
                raise TaskCancelledException("LLM 串流在傳輸中被 Client 取消")
                
            yield chunk
            try:
                text = chunk.decode("utf-8", errors="ignore")
                buffer += text
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    
                    if line.startswith("{") and line.endswith("}"):
                        data = json.loads(line)
                        if "response" in data:
                            collected_response_text += str(data["response"])
                        elif "message" in data and isinstance(data["message"], dict):
                            collected_response_text += str(data["message"].get("content", ""))
                            
                        if "prompt_eval_count" in data and data["prompt_eval_count"]:
                            prompt_tokens = int(data["prompt_eval_count"])
                        if "eval_count" in data and data["eval_count"]:
                            completion_tokens = int(data["eval_count"])
                        if "model" in data and data["model"]:
                            resp_model = data["model"]
                    elif line.startswith("data:"):
                        sse_content = line[5:].strip()
                        if sse_content == "[DONE]":
                            continue
                        data = json.loads(sse_content)
                        if "choices" in data and len(data["choices"]) > 0:
                            delta = data["choices"][0].get("delta", {})
                            if "content" in delta and delta["content"]:
                                collected_response_text += str(delta["content"])
                        if "usage" in data and data["usage"]:
                            usage = data["usage"]
                            if "prompt_tokens" in usage:
                                prompt_tokens = int(usage["prompt_tokens"])
                            if "completion_tokens" in usage:
                                completion_tokens = int(usage["completion_tokens"])
                        if "model" in data and data["model"]:
                            resp_model = data["model"]
            except Exception:
                pass
    finally:
        duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
        log_usage(
            key_id=key_id,
            endpoint=endpoint,
            model=_with_node(resp_model or req_model, node_name),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            duration_ms=duration_ms,
            status_code=response.status_code,
            request_content=req_content_str,
            response_content=collected_response_text
        )

async def execute_proxy_handler(
    request_method: str,
    url: str,
    headers: dict,
    req_body: bytes,
    is_stream: bool,
    key_info: dict,
    endpoint: str,
    req_model: str,
    req_content_str: str,
    target_node_name: str = "Local Master (母機)",
    target_node_id: str = "local",
    task_id: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None
):
    client = httpx.AsyncClient()
    start_time = get_taiwan_now()
    
    if cancel_event and cancel_event.is_set():
        await client.aclose()
        raise TaskCancelledException(f"任務 '{task_id}' 已被取消")
        
    try:
        if is_stream:
            req = client.build_request(
                method=request_method,
                url=url,
                headers=headers,
                content=req_body,
                timeout=120.0
            )
            response = await client.send(req, stream=True)
            
            if response.status_code >= 400:
                body = await response.aread()
                await client.aclose()
                err_text = body.decode("utf-8", errors="ignore")
                duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
                log_usage(
                    key_id=key_info["id"],
                    endpoint=endpoint,
                    model=_with_node(req_model, target_node_name),
                    prompt_tokens=0,
                    completion_tokens=0,
                    duration_ms=duration_ms,
                    status_code=response.status_code,
                    request_content=req_content_str,
                    response_content=err_text
                )
                raise HTTPException(status_code=response.status_code, detail=err_text)

            stream_headers = dict(response.headers)
            stream_headers["X-Dispatched-Node"] = urllib.parse.quote(target_node_name)
            stream_headers["X-Dispatched-Node-Id"] = str(target_node_id)
            return StreamingResponse(
                stream_proxy_generator(response, key_info["id"], endpoint, req_model, start_time, req_content_str, cancel_event, node_name=target_node_name),
                status_code=response.status_code,
                headers=stream_headers
            )
        else:
            response = await client.request(
                method=request_method,
                url=url,
                headers=headers,
                content=req_body,
                timeout=120.0
            )
            resp_body = response.content
            
            prompt_tokens = 0
            completion_tokens = 0
            resp_model = req_model
            resp_content_str = None
            
            try:
                content_type = response.headers.get("content-type", "")
                if "application/json" in content_type:
                    data = json.loads(resp_body.decode("utf-8", errors="ignore"))
                    if "response" in data:
                        resp_content_str = str(data["response"])
                    elif "message" in data and isinstance(data["message"], dict):
                        resp_content_str = str(data["message"].get("content", ""))
                    elif "choices" in data and len(data["choices"]) > 0:
                        msg = data["choices"][0].get("message", {})
                        resp_content_str = msg.get("content", "")
                        
                    if "prompt_eval_count" in data or "eval_count" in data:
                        prompt_tokens = data.get("prompt_eval_count", 0)
                        completion_tokens = data.get("eval_count", 0)
                        if "model" in data:
                            resp_model = data["model"]
                    elif "usage" in data and data["usage"]:
                        usage = data["usage"]
                        prompt_tokens = usage.get("prompt_tokens", 0)
                        completion_tokens = usage.get("completion_tokens", 0)
                        if "model" in data:
                            resp_model = data["model"]
            except:
                resp_content_str = resp_body.decode("utf-8", errors="ignore")
                
            duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
            log_usage(
                key_id=key_info["id"],
                endpoint=endpoint,
                model=_with_node(resp_model or req_model, target_node_name),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                duration_ms=duration_ms,
                status_code=response.status_code,
                request_content=req_content_str,
                response_content=resp_content_str
            )

            await client.aclose()
            resp_headers = dict(response.headers)
            resp_headers["X-Dispatched-Node"] = urllib.parse.quote(target_node_name)
            resp_headers["X-Dispatched-Node-Id"] = str(target_node_id)
            return Response(
                content=resp_body,
                status_code=response.status_code,
                headers=resp_headers
            )
            
    except TaskCancelledException as ce:
        await client.aclose()
        raise HTTPException(
            status_code=499,
            detail="任務已被 Client 取消",
            headers={"X-Dispatched-Node": urllib.parse.quote(target_node_name), "X-Dispatched-Node-Id": str(target_node_id)}
        )
    except httpx.RequestError as e:
        await client.aclose()
        duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
        log_usage(
            key_id=key_info["id"],
            endpoint=endpoint,
            model=_with_node(req_model, target_node_name),
            prompt_tokens=0,
            completion_tokens=0,
            duration_ms=duration_ms,
            status_code=status.HTTP_502_BAD_GATEWAY,
            request_content=req_content_str,
            response_content=f"無法連接到 Ollama 伺服器: {e}"
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"無法連接到 Ollama 伺服器: {e}",
            headers={"X-Dispatched-Node": urllib.parse.quote(target_node_name), "X-Dispatched-Node-Id": str(target_node_id)}
        )
    except Exception as e:
        await client.aclose()
        raise e

async def execute_remote_proxy_handler(
    target_node: dict,
    request_method: str,
    path: str,
    api_prefix: str,
    headers: dict,
    req_body: bytes,
    is_stream: bool,
    key_info: dict,
    endpoint: str,
    req_model: str,
    req_content_str: str,
    priority: int,
    query_str: str = "",
    task_id: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None
):
    client = httpx.AsyncClient(timeout=180.0, follow_redirects=True, verify=False)
    start_time = get_taiwan_now()
    
    if cancel_event and cancel_event.is_set():
        await client.aclose()
        raise TaskCancelledException(f"任務 '{task_id}' 已被取消")
        
    forward_headers = {k: v for k, v in headers.items() if k.lower() not in ["host", "authorization", "content-length"]}
    forward_headers["Authorization"] = f"Bearer {target_node['api_key']}"
    forward_headers["X-Priority"] = str(priority)
    
    target_api_prefix = "v1" if api_prefix == "v2" else api_prefix
    worker_url = f"{target_node['base_url'].rstrip('/')}/{target_api_prefix}/{path}"
    if query_str:
        worker_url += f"?{query_str}"
        
    try:
        if is_stream:
            req = client.build_request(
                method=request_method,
                url=worker_url,
                headers=forward_headers,
                content=req_body
            )
            response = await client.send(req, stream=True)
            if response.status_code >= 400:
                body = await response.aread()
                await client.aclose()
                err_text = body.decode("utf-8", errors="ignore")
                duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
                log_usage(
                    key_id=key_info["id"],
                    endpoint=endpoint,
                    model=f"{req_model or 'llm'} [{target_node['name']}]",
                    prompt_tokens=0,
                    completion_tokens=0,
                    duration_ms=duration_ms,
                    status_code=response.status_code,
                    request_content=req_content_str,
                    response_content=err_text
                )
                raise HTTPException(status_code=response.status_code, detail=err_text)
                
            async def _stream_wrapper():
                try:
                    async for chunk in stream_proxy_generator(
                        response,
                        key_info["id"],
                        endpoint,
                        req_model,
                        start_time,
                        req_content_str,
                        cancel_event,
                        node_name=target_node["name"]
                    ):
                        yield chunk
                finally:
                    await client.aclose()

            remote_stream_headers = {
                "X-Dispatched-Node": urllib.parse.quote(target_node["name"]),
                "X-Dispatched-Node-Id": str(target_node["id"])
            }
            return StreamingResponse(
                _stream_wrapper(),
                media_type="text/event-stream",
                headers=remote_stream_headers
            )
        else:
            response = await client.request(
                method=request_method,
                url=worker_url,
                headers=forward_headers,
                content=req_body
            )
            resp_body = response.content
            duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
            
            prompt_tokens = 0
            completion_tokens = 0
            resp_model = req_model
            resp_content_str = None
            try:
                data = response.json()
                if "usage" in data and data["usage"]:
                    usage = data["usage"]
                    prompt_tokens = int(usage.get("prompt_tokens", 0))
                    completion_tokens = int(usage.get("completion_tokens", 0))
                if "model" in data and data["model"]:
                    resp_model = data["model"]
                if "choices" in data and isinstance(data["choices"], list) and len(data["choices"]) > 0:
                    first_choice = data["choices"][0]
                    if "message" in first_choice and "content" in first_choice["message"]:
                        resp_content_str = str(first_choice["message"]["content"])
                    elif "text" in first_choice:
                        resp_content_str = str(first_choice["text"])
                elif "response" in data:
                    resp_content_str = str(data["response"])
                elif "message" in data and isinstance(data["message"], dict):
                    resp_content_str = str(data["message"].get("content", ""))
                else:
                    resp_content_str = json.dumps(data, ensure_ascii=False, indent=2)
            except Exception:
                resp_content_str = resp_body.decode("utf-8", errors="ignore")
                
            log_usage(
                key_id=key_info["id"],
                endpoint=endpoint,
                model=f"{resp_model or req_model} [{target_node['name']}]",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                duration_ms=duration_ms,
                status_code=response.status_code,
                request_content=req_content_str,
                response_content=resp_content_str
            )
            
            await client.aclose()
            resp_headers = dict(response.headers)
            resp_headers["X-Dispatched-Node"] = urllib.parse.quote(target_node["name"])
            resp_headers["X-Dispatched-Node-Id"] = str(target_node["id"])
            return Response(
                content=resp_body,
                status_code=response.status_code,
                headers=resp_headers
            )
    except TaskCancelledException as ce:
        await client.aclose()
        raise HTTPException(
            status_code=499,
            detail="任務已被 Client 取消",
            headers={"X-Dispatched-Node": urllib.parse.quote(target_node["name"]), "X-Dispatched-Node-Id": str(target_node["id"])}
        )
    except httpx.RequestError as e:
        await client.aclose()
        duration_ms = int((get_taiwan_now() - start_time).total_seconds() * 1000)
        log_usage(
            key_id=key_info["id"],
            endpoint=endpoint,
            model=f"{req_model or 'llm'} [{target_node['name']}]",
            prompt_tokens=0,
            completion_tokens=0,
            duration_ms=duration_ms,
            status_code=status.HTTP_502_BAD_GATEWAY,
            request_content=req_content_str,
            response_content=f"無法連接到客體算力節點 ({target_node['name']}): {e}"
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"無法連接到客體算力節點 ({target_node['name']}): {e}",
            headers={"X-Dispatched-Node": urllib.parse.quote(target_node["name"]), "X-Dispatched-Node-Id": str(target_node["id"])}
        )
    except Exception as e:
        await client.aclose()
        raise e

async def execute_unified_llm_handler(
    initial_node: dict,
    request_method: str,
    path: str,
    api_prefix: str,
    headers: dict,
    req_body: bytes,
    is_stream: bool,
    key_info: dict,
    endpoint: str,
    req_model: Optional[str],
    req_content_str: str,
    priority: int,
    query_str: str = "",
    task_id: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None,
    _selected_node: Optional[dict] = None
):
    target_node = _selected_node or initial_node
    eff_model = req_model
    eff_body = req_body

    # 若請求的模型為無 Tag 簡稱 (例如 "gemma3") 且目標節點未安裝 ":latest" 但有其他 Tag (例如 "gemma3:12b")，自動對應至真實安裝之模型名稱
    if eff_model and eff_body:
        node_models = target_node.get("discovered_models", [])
        if isinstance(node_models, str):
            try:
                node_models = json.loads(node_models)
            except Exception:
                node_models = []
        if node_models:
            lower_map = {m.lower(): m for m in node_models if ":" in m or m == eff_model}
            req_lower = eff_model.lower()
            if req_lower not in lower_map and f"{req_lower}:latest" not in lower_map:
                base_lower = req_lower.split(":")[0]
                matched_full = next((m for m in node_models if ":" in m and m.split(":")[0].lower() == base_lower), None)
                if matched_full:
                    try:
                        b_json = json.loads(eff_body.decode("utf-8", errors="ignore"))
                        b_json["model"] = matched_full
                        eff_body = json.dumps(b_json).encode("utf-8")
                        eff_model = matched_full
                    except Exception:
                        pass

    if target_node.get("is_local") or target_node["id"] == "local":
        target_api_prefix = "v1" if api_prefix == "v2" else api_prefix
        url = f"{OLLAMA_BASE_URL}/{target_api_prefix}/{path}"
        if query_str:
            url += f"?{query_str}"

        return await execute_proxy_handler(
            request_method=request_method,
            url=url,
            headers=headers,
            req_body=eff_body,
            is_stream=is_stream,
            key_info=key_info,
            endpoint=endpoint,
            req_model=eff_model or "llm",
            req_content_str=req_content_str,
            target_node_name=target_node.get("name", "Local Master (母機)"),
            target_node_id=target_node.get("id", "local"),
            task_id=task_id,
            cancel_event=cancel_event
        )
    else:
        return await execute_remote_proxy_handler(
            target_node=target_node,
            request_method=request_method,
            path=path,
            api_prefix=api_prefix,
            headers=headers,
            req_body=eff_body,
            is_stream=is_stream,
            key_info=key_info,
            endpoint=endpoint,
            req_model=eff_model or "llm",
            req_content_str=req_content_str,
            priority=priority,
            query_str=query_str,
            task_id=task_id,
            cancel_event=cancel_event
        )

async def handle_proxy(request: Request, path: str, api_prefix: str, priority_override: Optional[int] = None):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少有效的 Authorization: Bearer <API_KEY> 金鑰"
        )
        
    api_key_str = auth_header.split(" ")[1]
    key_info = verify_key(api_key_str)
    if not key_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="無效或已被停用的 API 金鑰"
        )
        
    req_body = await request.body()
    req_model = None
    is_stream = False
    req_content_str = None
    body_priority = None
    
    target_node_id = request.headers.get("X-Target-Node-Id")
    hdr_sec = request.headers.get("X-Security-Level")
    security_level = int(hdr_sec) if hdr_sec and hdr_sec.isdigit() else None
    
    if req_body:
        try:
            body_json = json.loads(req_body.decode("utf-8", errors="ignore"))
            req_model = body_json.get("model")
            body_priority = body_json.get("priority")
            
            if not target_node_id and body_json.get("target_node_id"):
                target_node_id = str(body_json["target_node_id"])
            if security_level is None and body_json.get("security_level") is not None:
                try:
                    security_level = int(body_json["security_level"])
                except (ValueError, TypeError):
                    pass
            
            if "prompt" in body_json:
                req_content_str = str(body_json["prompt"])
            elif "messages" in body_json and isinstance(body_json["messages"], list):
                messages_summary = []
                for msg in body_json["messages"]:
                    role = msg.get("role", "user")
                    content = msg.get("content", "")
                    messages_summary.append(f"[{role}]: {content}")
                req_content_str = "\n".join(messages_summary)
            else:
                req_content_str = json.dumps(body_json, ensure_ascii=False, indent=2)
                
            if path in ["embeddings", "embed"] or path.endswith("/embeddings") or path.endswith("/embed"):
                is_stream = False
            elif api_prefix == "api":
                is_stream = body_json.get("stream", True)
            else:
                is_stream = body_json.get("stream", False)

            # 剔除路由自訂額外欄位，避免第三方轉發或 Ollama 解析非標準欄位報錯
            modified_body = False
            for extra_key in ["target_node_id", "security_level"]:
                if extra_key in body_json:
                    del body_json[extra_key]
                    modified_body = True
            if modified_body:
                req_body = json.dumps(body_json).encode("utf-8")
        except:
            req_content_str = req_body.decode("utf-8", errors="ignore")
            
    headers = {
        k: v for k, v in request.headers.items()
        if k.lower() not in ["host", "authorization", "content-length"]
    }

    # 確定計算優先權數字：priority_override -> body_priority -> Header -> 預設值
    eff_priority = 999
    if priority_override is not None:
        eff_priority = priority_override
    elif body_priority is not None:
        try:
            eff_priority = int(body_priority)
        except ValueError:
            eff_priority = 10
    else:
        eff_priority = extract_priority(request, default_priority=10 if api_prefix == "v2" else 999)

    # 先驗證是否存在至少一台符合權限/機密分級/模型能力之候選節點 (忽略當下槽位是否全滿)
    if target_node_id and target_node_id.strip() and target_node_id.strip().lower() != "auto":
        specified_node = global_cluster_manager.get_node(target_node_id.strip())
        if specified_node and not global_cluster_manager.node_supports_task(specified_node, "llm"):
            raise HTTPException(
                status_code=400,
                detail=f"指定節點 '{specified_node.get('name', target_node_id)}' 未啟用語言模型 (LLM) 推論服務！"
            )

    target_node = global_cluster_manager.select_best_node(
        model_name=req_model,
        task_type="llm",
        allowed_node_ids=key_info.get("allowed_node_ids", "*"),
        target_node_id=target_node_id,
        security_level=security_level,
        key_info=key_info,
        only_available_slot=False
    )
    if not target_node:
        raise HTTPException(
            status_code=503,
            detail="目前無可用算力節點可處置此請求 (可能因所有符合模型之節點皆離線，或您的 API Key/機密等級限制無權存取相應節點)"
        )

    is_auto_select = not target_node_id or target_node_id.lower() == "auto"

    def _llm_node_selector(only_available_slot: bool = False):
        return global_cluster_manager.select_best_node(
            model_name=req_model,
            task_type="llm",
            allowed_node_ids=key_info.get("allowed_node_ids", "*"),
            target_node_id=target_node_id,
            security_level=security_level,
            key_info=key_info,
            only_available_slot=only_available_slot
        )

    return await global_scheduler.submit_task(
        eff_priority,
        "llm",
        f"/{api_prefix}/{path}",
        execute_unified_llm_handler,
        target_node,
        request.method,
        path,
        api_prefix,
        headers,
        req_body,
        is_stream,
        key_info,
        f"/{api_prefix}/{path}",
        req_model,
        req_content_str or "",
        eff_priority,
        request.url.query or "",
        _target_node_id="auto" if is_auto_select else target_node["id"],
        _node_selector=_llm_node_selector if is_auto_select else None,
        _key_name=key_info.get("name", "未知金鑰"),
        _security_level=security_level or 5,
        _model_name=req_model or "llm",
        _target_desc=_format_target_desc(target_node_id, target_node),
        _custom_task_id=request.headers.get("X-Client-Task-Id")
    )

@app.api_route("/v2/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD", "PATCH"])
async def proxy_v2(path: str, request: Request):
    return await handle_proxy(request, path, "v2")

@app.api_route("/v1/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD", "PATCH"])
async def proxy_v1(path: str, request: Request):
    # V1 API 預設自動設定 priority=999 最低優先權排隊
    return await handle_proxy(request, path, "v1", priority_override=999)

@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD", "PATCH"])
async def proxy_api(path: str, request: Request):
    return await handle_proxy(request, path, "api", priority_override=999)

app.mount("/static", ProtectedStaticFiles(directory=static_dir), name="static")
