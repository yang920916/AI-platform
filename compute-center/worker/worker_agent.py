"""
Ollama & AI Gateway 5.2 - 極簡算力客體代理 (Lightweight Worker Agent v5.2)
==================================================================
專為 GPU 算力機 (3090, GB10, 3060, Spark 等) 設計的超輕量執行端。
- 零 SQLite 資料庫、零 WebUI、零 JWT 會話，佔用極低。
- 專注於高效能 LLM (Ollama) 與 Whisper 語音推論轉發。
- 完整支援 SSE 串流 (Streaming)、心跳探測與硬體狀態監控。
- 支援透過環境變數或命令行參數設定，支援自動向母體報到 (Auto-Registration)。
"""

import os
import sys
import time
import json
import asyncio
import argparse
import logging
from typing import Optional, List, Dict, Any

import httpx
from fastapi import FastAPI, Request, Response, HTTPException, status, UploadFile, File, Form, Header
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

# ----------------- 基本設定 -----------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("worker_agent")

WORKER_PORT = int(os.getenv("WORKER_PORT", "8090"))
WORKER_HOST = os.getenv("WORKER_HOST", "0.0.0.0")
WORKER_API_KEY = os.getenv("WORKER_API_KEY", "sk-worker-default-secret")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
MASTER_URL = os.getenv("MASTER_URL", "").rstrip("/")
WORKER_NODE_NAME = os.getenv("WORKER_NODE_NAME", "")
# 母機設定了 CLUSTER_REGISTER_TOKEN 時，報到請求必須帶同一個值（X-Register-Token）。
CLUSTER_REGISTER_TOKEN = os.getenv("CLUSTER_REGISTER_TOKEN", "").strip()

def register_headers() -> dict:
    return {"X-Register-Token": CLUSTER_REGISTER_TOKEN} if CLUSTER_REGISTER_TOKEN else {}

# 檢測 CPU 型號與核心數
def get_system_cpu_info() -> str:
    """獲取主機真實 CPU 型號與核心數 (跨平台支援 Windows winreg / Linux /proc/cpuinfo)"""
    cores = os.cpu_count() or 4
    if os.name == "nt":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            name, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            clean_name = " ".join(str(name).split())
            if clean_name:
                return f"{clean_name} ({cores}T)"
        except Exception:
            pass
    if os.path.exists("/proc/cpuinfo"):
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                for line in f:
                    if "model name" in line:
                        m_name = " ".join(line.split(":", 1)[1].split())
                        return f"{m_name} ({cores}T)"
        except Exception:
            pass
    return f"主機處理器 ({cores} 執行緒)"

CPU_NAME = get_system_cpu_info()

# 檢測 GPU (支援 torch 或極簡環境下的 nvidia-smi)
GPU_AVAILABLE = False
GPU_NAME = "CPU"
try:
    import torch
    if torch.cuda.is_available():
        GPU_AVAILABLE = True
        GPU_NAME = torch.cuda.get_device_name(0)
except Exception:
    pass

if not GPU_AVAILABLE:
    try:
        import subprocess
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            timeout=3,
            stderr=subprocess.DEVNULL
        ).decode("utf-8").strip()
        if out:
            GPU_AVAILABLE = True
            GPU_NAME = out.splitlines()[0].strip()
    except Exception:
        pass

# 嘗試載入本地 Whisper (若有安裝 faster-whisper / transformers 或設定外部 WHISPER_BASE_URL)
HAS_WHISPER = False
try:
    try:
        from whisper_service import transcribe_audio, get_audio_models
    except ImportError:
        from app.whisper_service import transcribe_audio, get_audio_models
    import importlib.util
    if (
        importlib.util.find_spec("faster_whisper") is not None
        or importlib.util.find_spec("transformers") is not None
        or bool(os.getenv("WHISPER_BASE_URL", "").strip())
    ):
        HAS_WHISPER = True
except Exception:
    pass

# 追蹤當前運行中任務數 (5.2 雙軌獨立計數 + 多重語音平行槽位與微切片讓位)
active_tasks_lock = asyncio.Lock()
active_tasks_count = 0
active_llm_count = 0
active_audio_count = 0
AUDIO_MAX_CONCURRENCY = int(os.getenv("WORKER_AUDIO_CONCURRENCY", "2"))
audio_gpu_sem = asyncio.Semaphore(AUDIO_MAX_CONCURRENCY)
waiting_audio_priorities: Dict[str, int] = {}

from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    active_key = get_active_worker_key()
    logger.info("=" * 60)
    logger.info("🚀 AI算力管理中心 5.2 - 極簡算力客體 (Worker Agent) 啟動完畢")
    logger.info(f"💻 硬體檢測: {GPU_NAME} (CUDA: {GPU_AVAILABLE})")
    logger.info(f"🔗 本地 Ollama 連結目標: {OLLAMA_BASE_URL}")
    logger.info(f"📡 母體自動報到目標: {MASTER_URL or '未設定'}")
    logger.info(f"🔑 客體金鑰保護: {'已啟用 (' + active_key + ')' if active_key else '未啟用'}")
    logger.info(f"🎙️ Whisper 語音推論: {'已啟用 (FP16 + Batch + 3分鐘切片讓位)' if HAS_WHISPER else '未啟用 (純 LLM 輕量模式)'}")
    logger.info("=" * 60)
    asyncio.create_task(try_auto_register())
    yield

app = FastAPI(title="AI算力管理中心 5.2 - Worker Agent", version="5.2-worker", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ----------------- 權限驗證中介 -----------------
KEY_FILE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".worker_key")

def get_active_worker_key() -> str:
    """動態取得當前生效之 Worker API Key (若存在 .worker_key 則優先讀取，支援免重啟熱更新金鑰)"""
    if os.path.exists(KEY_FILE_PATH):
        try:
            with open(KEY_FILE_PATH, "r", encoding="utf-8") as f:
                k = f.read().strip()
                if k:
                    return k
        except Exception:
            pass
    return os.getenv("WORKER_API_KEY", WORKER_API_KEY)

def verify_worker_auth(request: Request):
    """驗證母體傳入之 Authorization Bearer Token"""
    current_key = get_active_worker_key()
    if not current_key or current_key == "*":
        return True
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="未授權：請提供有效的 Bearer API Key")
    token = auth_header[7:].strip()
    if token != current_key:
        raise HTTPException(status_code=403, detail="金鑰錯誤：存取此客體算力節點遭拒絕")
    return True

# ----------------- 健康與硬體探測端點 -----------------
def get_worker_capabilities() -> List[str]:
    caps = ["llm", "embedding"]
    if HAS_WHISPER:
        caps.append("audio")
    caps.append("telemetry")
    return caps

@app.get("/")
@app.get("/health")
async def health_check():
    """提供母體快速測量延遲 (Ping) 與狀態"""
    return {
        "status": "online",
        "role": "worker",
        "gpu_name": GPU_NAME,
        "cpu_name": CPU_NAME,
        "gpu_available": GPU_AVAILABLE,
        "active_tasks": active_tasks_count,
        "active_llm_tasks": active_llm_count,
        "active_audio_tasks": active_audio_count,
        "has_whisper": HAS_WHISPER,
        "version": "v5.2-worker",
        "capabilities": get_worker_capabilities()
    }

_WORKER_TELEMETRY_CACHE = {"ts": 0.0, "data": None}


def _safe_float_val(val):
    if val is None:
        return None
    s = str(val).strip()
    if not s or "N/A" in s.upper() or "ERR" in s.upper():
        return None
    try:
        return float(s)
    except Exception:
        return None


def collect_worker_hardware_telemetry(ttl_seconds: float = 3.0) -> dict:
    """
    客體硬體效能與溫度探測器 (內建 3 秒快取，搭心跳順風車回傳，零額外 API 負擔)
    """
    now = time.time()
    if _WORKER_TELEMETRY_CACHE["data"] is not None and (now - _WORKER_TELEMETRY_CACHE["ts"]) < ttl_seconds:
        return dict(_WORKER_TELEMETRY_CACHE["data"])

    telemetry = {
        "gpu_temp_c": None,
        "gpu_util_pct": None,
        "vram_used_gb": None,
        "vram_total_gb": None,
        "power_draw_w": None,
        "power_limit_w": None,
        "telemetry_source": "estimated",
        "sampled_at": int(now)
    }

    try:
        import subprocess
        creationflags = 0x08000000 if os.name == "nt" else 0
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total,power.draw,power.limit",
                "--format=csv,noheader,nounits"
            ],
            timeout=2.0,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags
        ).decode("utf-8", errors="ignore").strip()
        if out:
            parts = [p.strip() for p in out.splitlines()[0].split(",")]
            if len(parts) >= 7:
                t_c = _safe_float_val(parts[1])
                u_p = _safe_float_val(parts[2])
                m_used = _safe_float_val(parts[3])
                m_tot = _safe_float_val(parts[4])
                p_draw = _safe_float_val(parts[5])
                p_lim = _safe_float_val(parts[6])
                if t_c is not None:
                    telemetry["gpu_temp_c"] = int(round(t_c))
                if u_p is not None:
                    telemetry["gpu_util_pct"] = int(round(u_p))
                if m_used is not None and m_tot is not None and m_tot > 0:
                    telemetry["vram_used_gb"] = round(m_used / 1024.0, 2)
                    telemetry["vram_total_gb"] = round(m_tot / 1024.0, 2)
                if p_draw is not None:
                    telemetry["power_draw_w"] = round(p_draw, 1)
                if p_lim is not None:
                    telemetry["power_limit_w"] = round(p_lim, 1)
                telemetry["telemetry_source"] = "nvidia-smi"
    except Exception:
        pass

    # 若為 Unified Memory (如 GB10 128GB) 導致 nvidia-smi memory.total 為 N/A，改由 torch.cuda 或 /proc/meminfo 讀取
    if telemetry["vram_total_gb"] is None:
        try:
            import torch
            if torch.cuda.is_available():
                free_b, total_b = torch.cuda.mem_get_info(0)
                if total_b > 0:
                    telemetry["vram_total_gb"] = round(total_b / (1024 ** 3), 2)
                    telemetry["vram_used_gb"] = round((total_b - free_b) / (1024 ** 3), 2)
                    if telemetry["telemetry_source"] == "estimated":
                        telemetry["telemetry_source"] = "torch.cuda"
        except Exception:
            pass

    if telemetry["vram_total_gb"] is None and os.path.exists("/proc/meminfo"):
        try:
            mem_info = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        mem_info[k.strip()] = int(v.strip().split()[0])
            total_kb = mem_info.get("MemTotal", 0)
            avail_kb = mem_info.get("MemAvailable", mem_info.get("MemFree", 0))
            if total_kb > 0:
                telemetry["vram_total_gb"] = round(total_kb / (1024 * 1024), 2)
                telemetry["vram_used_gb"] = round((total_kb - avail_kb) / (1024 * 1024), 2)
                if telemetry["telemetry_source"] == "estimated":
                    telemetry["telemetry_source"] = "unified_meminfo"
        except Exception:
            pass

    _WORKER_TELEMETRY_CACHE["ts"] = now
    _WORKER_TELEMETRY_CACHE["data"] = dict(telemetry)
    return telemetry


@app.get("/api/admin/stats")
async def worker_stats(request: Request):
    """母體儀表板探測硬體規格、即時負載與順風車硬體遙測 (溫度/顯存/功耗)"""
    verify_worker_auth(request)
    
    ollama_online = False
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            ollama_online = (r.status_code == 200)
    except Exception:
        pass

    return {
        "gpu_name": GPU_NAME,
        "cpu_name": CPU_NAME,
        "gpu_available": GPU_AVAILABLE,
        "active_tasks": active_tasks_count,
        "active_llm_tasks": active_llm_count,
        "active_audio_tasks": active_audio_count,
        "ollama_online": ollama_online,
        "hardware_telemetry": collect_worker_hardware_telemetry(),
        "role": "worker"
    }

@app.get("/v2/tasks")
async def list_worker_tasks(request: Request):
    """回報目前負載狀態以供母體動態負載平衡調度"""
    verify_worker_auth(request)
    tasks_list = (
        [{"status": "running", "task_type": "llm"} for _ in range(active_llm_count)]
        + [{"status": "running", "task_type": "audio"} for _ in range(active_audio_count)]
    )
    return {
        "active_tasks": active_tasks_count,
        "active_llm_tasks": active_llm_count,
        "active_audio_tasks": active_audio_count,
        "tasks": tasks_list
    }

# ----------------- Ollama 代理端點 -----------------
@app.get("/api/tags")
async def proxy_ollama_tags(request: Request):
    """母體自動探測本機擁有的 LLM 模型清單"""
    verify_worker_auth(request)
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            r = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            return Response(content=r.content, status_code=r.status_code, media_type="application/json")
        except Exception:
            await auto_detect_ollama_url()
            try:
                r = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
                return Response(content=r.content, status_code=r.status_code, media_type="application/json")
            except Exception as e2:
                return JSONResponse(status_code=503, content={"error": f"無法連接本機 Ollama 服務 ({OLLAMA_BASE_URL}): {str(e2)}", "models": []})

@app.post("/api/show")
async def proxy_ollama_show(request: Request):
    verify_worker_auth(request)
    body = await request.body()
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            r = await client.post(f"{OLLAMA_BASE_URL}/api/show", content=body, headers={"Content-Type": "application/json"})
            return Response(content=r.content, status_code=r.status_code, media_type="application/json")
        except Exception as e:
            return JSONResponse(status_code=503, content={"error": str(e)})

@app.get("/api/ps")
async def proxy_ollama_ps(request: Request):
    verify_worker_auth(request)
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{OLLAMA_BASE_URL}/api/ps")
            return Response(content=r.content, status_code=r.status_code, media_type="application/json")
        except Exception as e:
            return JSONResponse(status_code=503, content={"error": str(e), "models": []})

# ----------------- LLM 推論轉發 (V1, V2, 及 Ollama 原生 /api/generate 與 /api/chat) -----------------
async def _forward_llm_request(request: Request, upstream_path: str, default_stream: bool = False):
    global active_tasks_count, active_llm_count
    verify_worker_auth(request)
    
    body = await request.body()
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        data = {}
        
    is_stream = data.get("stream", default_stream)
    priority = request.headers.get("X-Priority", "10")
    
    # 增加運行中任務計數
    async with active_tasks_lock:
        active_tasks_count += 1
        active_llm_count += 1
    t0 = time.time()
    stream_started = False
    
    try:
        client = httpx.AsyncClient(timeout=300.0)
        target_url = f"{OLLAMA_BASE_URL}{upstream_path}"
        try:
            req = client.build_request(
                method="POST",
                url=target_url,
                content=body,
                headers={"Content-Type": "application/json"}
            )
            upstream_resp = await client.send(req, stream=is_stream)
        except Exception:
            await auto_detect_ollama_url()
            target_url = f"{OLLAMA_BASE_URL}{upstream_path}"
            req = client.build_request(
                method="POST",
                url=target_url,
                content=body,
                headers={"Content-Type": "application/json"}
            )
            upstream_resp = await client.send(req, stream=is_stream)
        
        if is_stream:
            if upstream_resp.status_code >= 400:
                err_content = await upstream_resp.aread()
                await client.aclose()
                return Response(content=err_content, status_code=upstream_resp.status_code, media_type="application/json")

            async def _stream_generator():
                try:
                    async for chunk in upstream_resp.aiter_bytes():
                        yield chunk
                finally:
                    await client.aclose()
                    global active_tasks_count, active_llm_count
                    async with active_tasks_lock:
                        active_tasks_count = max(0, active_tasks_count - 1)
                        active_llm_count = max(0, active_llm_count - 1)
                    logger.info(f"⚡ [Worker Stream 完成] 耗時: {time.time()-t0:.2f}s (端點: {upstream_path}, 優先權: {priority})")

            stream_started = True
            return StreamingResponse(
                _stream_generator(),
                status_code=upstream_resp.status_code,
                headers=dict(upstream_resp.headers)
            )
        else:
            await client.aclose()
            return Response(content=upstream_resp.content, status_code=upstream_resp.status_code, media_type="application/json")
            
    except Exception as e:
        logger.error(f"❌ [Worker 推論轉發失敗 ({OLLAMA_BASE_URL}{upstream_path})]: {e}")
        return JSONResponse(status_code=502, content={"error": f"客體節點 Ollama 轉發失敗 ({OLLAMA_BASE_URL}{upstream_path}): {str(e)}"})
    finally:
        if not stream_started:
            async with active_tasks_lock:
                active_tasks_count = max(0, active_tasks_count - 1)
                active_llm_count = max(0, active_llm_count - 1)
            logger.info(f"⚡ [Worker 請求結束] 耗時: {time.time()-t0:.2f}s (端點: {upstream_path}, 優先權: {priority})")

@app.post("/v1/chat/completions")
@app.post("/v2/chat/completions")
async def chat_completions(request: Request):
    return await _forward_llm_request(request, "/v1/chat/completions", default_stream=False)

@app.post("/api/generate")
async def proxy_ollama_generate(request: Request):
    return await _forward_llm_request(request, "/api/generate", default_stream=True)

@app.post("/api/chat")
async def proxy_ollama_chat(request: Request):
    return await _forward_llm_request(request, "/api/chat", default_stream=True)

# 向量（embedding）：RAG 系統做知識庫索引與查詢用（nomic-embed-text 這類模型）。回應是一整份 JSON、不是串流，
# 所以預設不串流；母機的 /api/{path} 代理會依請求裡的 model 挑有這個模型的節點，再把路徑原樣轉到這裡。
@app.post("/api/embeddings")
async def proxy_ollama_embeddings(request: Request):
    return await _forward_llm_request(request, "/api/embeddings", default_stream=False)

@app.post("/api/embed")
async def proxy_ollama_embed(request: Request):
    return await _forward_llm_request(request, "/api/embed", default_stream=False)

@app.post("/v1/embeddings")
@app.post("/v2/embeddings")
async def openai_embeddings(request: Request):
    return await _forward_llm_request(request, "/v1/embeddings", default_stream=False)

# ----------------- 語音轉譯支援 (V1 & V2) -----------------
@app.get("/v2/audio/models")
async def list_audio_models(request: Request):
    verify_worker_auth(request)
    if HAS_WHISPER:
        try:
            return {"models": get_audio_models()}
        except Exception:
            pass
    return {"models": []}

@app.post("/v1/audio/transcriptions")
@app.post("/v2/audio/transcriptions")
async def audio_transcriptions(request: Request):
    verify_worker_auth(request)
    if not HAS_WHISPER:
        raise HTTPException(status_code=501, detail="此客體節點未安裝 Whisper 語音服務環境")
        
    global active_tasks_count, active_audio_count
    async with active_tasks_lock:
        active_tasks_count += 1
        active_audio_count += 1
    t0 = time.time()
    req_uid = f"w-audio-{int(t0*1000)}"
    
    try:
        form = await request.form()
        file = form.get("file")
        if not file:
            raise HTTPException(status_code=400, detail="缺少音訊檔案 (file)")
        model = form.get("model") or "whisper-1"
        language = form.get("language")
        prompt = form.get("prompt")
        response_format = form.get("response_format") or "json"
        raw_prio = form.get("priority") or request.headers.get("X-Priority") or "10"
        try:
            eff_prio = int(raw_prio)
        except Exception:
            eff_prio = 10

        file_bytes = await file.read()
        waiting_audio_priorities[req_uid] = eff_prio
        await audio_gpu_sem.acquire()
        waiting_audio_priorities.pop(req_uid, None)
        holding_sem = True

        async def _worker_yield_callback():
            nonlocal holding_sem
            if any(p < eff_prio for p in waiting_audio_priorities.values()):
                logger.info(f"🎙️ [Worker Yield] 長音檔 (P={eff_prio}) 暫停切片，讓位給高優先權短音訊...")
                if holding_sem:
                    audio_gpu_sem.release()
                    holding_sem = False
                while any(p < eff_prio for p in waiting_audio_priorities.values()):
                    await asyncio.sleep(0.2)
                await audio_gpu_sem.acquire()
                holding_sem = True
                logger.info(f"🎙️ [Worker Yield] 高優先權語音完成，恢復長音檔 (P={eff_prio}) 推論...")

        try:
            res = await transcribe_audio(
                file_bytes=file_bytes,
                filename=getattr(file, "filename", "audio.wav"),
                model_name=model,
                language=language,
                prompt=prompt,
                response_format=response_format,
                yield_callback=_worker_yield_callback
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"❌ 語音轉譯執行異常: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=str(e))
        finally:
            if holding_sem:
                audio_gpu_sem.release()
                holding_sem = False

        if response_format in ["text", "srt", "vtt"]:
            return Response(content=str(res), media_type="text/plain")
        return res
    finally:
        waiting_audio_priorities.pop(req_uid, None)
        async with active_tasks_lock:
            active_tasks_count = max(0, active_tasks_count - 1)
            active_audio_count = max(0, active_audio_count - 1)
        logger.info(f"🎙️ [Worker 語音轉譯完成] 耗時: {time.time()-t0:.2f}s")

# ----------------- 自動向母體註冊功能 (Auto-Registration) -----------------
def get_outbound_ip(master_url: str) -> str:
    """自動探測本機連往母體所使用的真實內網 IP"""
    try:
        from urllib.parse import urlparse
        import socket
        parsed = urlparse(master_url)
        target_host = parsed.hostname or "8.8.8.8"
        target_port = parsed.port or 80
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((target_host, target_port))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

async def auto_detect_ollama_url():
    """自動探測本機或宿主機可用的 Ollama 端點 (支援 host 模式與 bridge 容器模式)"""
    global OLLAMA_BASE_URL
    candidates = [
        OLLAMA_BASE_URL,
        "http://127.0.0.1:11434",
        "http://localhost:11434",
        "http://host.docker.internal:11434",
        "http://172.17.0.1:11434",
    ]
    seen = set()
    async with httpx.AsyncClient(timeout=2.0) as client:
        for url in candidates:
            if not url or url in seen:
                continue
            seen.add(url)
            try:
                r = await client.get(f"{url}/api/tags")
                if r.status_code == 200:
                    if OLLAMA_BASE_URL != url:
                        OLLAMA_BASE_URL = url
                        logger.info(f"🔗 自動偵測並切換至可用 Ollama 服務位址: {OLLAMA_BASE_URL}")
                    return
            except Exception:
                pass

def send_register_once(master_url: str, node_name: str, host: str, port: int, api_key: str) -> bool:
    """立即向母體發送一次單次報到與金鑰同步請求 (供 CLI 指令或啟動時呼叫)"""
    if not master_url:
        print("⚠️ 未設定 MASTER_URL，無法向母體報到。")
        return False
    my_name = node_name or f"Worker-{GPU_NAME.replace(' ', '_')}"
    detected_ip = host if host not in ("0.0.0.0", "127.0.0.1", "localhost") else get_outbound_ip(master_url)
    my_url = f"http://{detected_ip}:{port}"
    payload = {
        "name": my_name,
        "base_url": my_url,
        "api_key": api_key,
        "version": "v5.2-worker",
        "capabilities": get_worker_capabilities(),
        "gpu_name": GPU_NAME,
        "cpu_name": CPU_NAME
    }
    print(f"📡 正在向母體 ({master_url}) 發送報到與金鑰同步請求 (本機位址: {my_url})...")
    try:
        with httpx.Client(timeout=10.0) as client:
            res = client.post(f"{master_url.rstrip('/')}/api/admin/cluster/nodes/auto-register", json=payload, headers=register_headers())
            if res.status_code in (200, 201):
                print(f"✅ 成功向母體報到並同步最新金鑰！節點名稱: '{my_name}' ({my_url})")
                return True
            else:
                print(f"❌ 母體報到回傳異常狀態碼: {res.status_code} ({res.text[:200]})")
                return False
    except Exception as e:
        print(f"❌ 無法連線至母體 ({master_url}): {e}")
        return False

async def try_auto_register():
    await auto_detect_ollama_url()
    if not MASTER_URL:
        return
    await asyncio.sleep(1.5)
    
    my_name = WORKER_NODE_NAME or f"Worker-{GPU_NAME.replace(' ', '_')}"
    detected_ip = WORKER_HOST if WORKER_HOST not in ("0.0.0.0", "127.0.0.1", "localhost") else get_outbound_ip(MASTER_URL)
    my_url = f"http://{detected_ip}:{WORKER_PORT}"
    
    while True:
        current_key = get_active_worker_key()
        logger.info(f"📡 正在向母體 ({MASTER_URL}) 自動報到註冊節點 (本機位址: {my_url})...")
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                payload = {
                    "name": my_name,
                    "base_url": my_url,
                    "api_key": current_key,
                    "version": "v5.2-worker",
                    "capabilities": get_worker_capabilities(),
                    "gpu_name": GPU_NAME,
                    "cpu_name": CPU_NAME
                }
                res = await client.post(f"{MASTER_URL}/api/admin/cluster/nodes/auto-register", json=payload, headers=register_headers())
                if res.status_code in (200, 201):
                    logger.info(f"✅ 成功向母體註冊上線！節點名稱: '{my_name}' ({my_url})")
                    return
                else:
                    logger.warning(f"⚠️ 自動向母體註冊回傳狀態: {res.status_code} ({res.text[:100]})，將於 30 秒後重試")
        except Exception as e:
            logger.info(f"ℹ️ 無法連線母體 ({MASTER_URL}): {e}，將於 30 秒後自動重試...")
        await asyncio.sleep(30.0)

# ----------------- CLI 啟動入口 -----------------
def main():
    global WORKER_HOST, WORKER_PORT, WORKER_API_KEY, OLLAMA_BASE_URL, MASTER_URL, WORKER_NODE_NAME
    parser = argparse.ArgumentParser(description="AI算力管理中心 5.2 - 極簡算力客體 (Worker Agent)")
    parser.add_argument("--host", default=WORKER_HOST, help="綁定網址 (預設 0.0.0.0)")
    parser.add_argument("--port", type=int, default=WORKER_PORT, help="監聽通訊埠 (預設 8090)")
    parser.add_argument("--api-key", default=WORKER_API_KEY, help="母體連接此客體所需之 API 金鑰 (設為 auto 可自動生成)")
    parser.add_argument("--generate-key", action="store_true", help="隨機生成一組新的高強度 Worker API 金鑰、同步報到母體並啟動")
    parser.add_argument("--rotate-key", action="store_true", help="免重啟熱更新：立即重抽新金鑰並自動向母體報到同步後結束")
    parser.add_argument("--register", action="store_true", help="立即手動向母體發送一次報到與金鑰同步請求後結束")
    parser.add_argument("--ollama-url", default=OLLAMA_BASE_URL, help="客體本地 Ollama 網址 (預設 http://127.0.0.1:11434)")
    parser.add_argument("--master-url", default=MASTER_URL, help="母體伺服器網址 (若設定則啟動時自動向母體報到)")
    parser.add_argument("--name", default=WORKER_NODE_NAME, help="節點自訂名稱 (例如: GB10, 3090-Ubuntu)")
    parser.add_argument("--workers", type=int, default=1, help="Uvicorn Worker 進程數 (高併發建議設為 2~4)")
    
    args = parser.parse_args()

    if args.rotate_key or args.generate_key:
        import secrets
        new_key = f"sk-worker-{secrets.token_hex(16)}"
        with open(KEY_FILE_PATH, "w", encoding="utf-8") as f:
            f.write(new_key)
        print(f"🔑 已生成並寫入新 Worker API 金鑰 ({KEY_FILE_PATH}): {new_key}")
        args.api_key = new_key
        if args.rotate_key:
            send_register_once(args.master_url.rstrip("/"), args.name, args.host, args.port, args.api_key)
            return
    elif args.api_key.lower() == "auto" or os.path.exists(KEY_FILE_PATH):
        if os.path.exists(KEY_FILE_PATH):
            with open(KEY_FILE_PATH, "r", encoding="utf-8") as f:
                saved = f.read().strip()
                if saved:
                    args.api_key = saved
        elif args.api_key.lower() == "auto":
            import secrets
            new_key = f"sk-worker-{secrets.token_hex(16)}"
            with open(KEY_FILE_PATH, "w", encoding="utf-8") as f:
                f.write(new_key)
            args.api_key = new_key

    if args.register:
        send_register_once(args.master_url.rstrip("/"), args.name, args.host, args.port, args.api_key)
        return

    WORKER_HOST = args.host
    WORKER_PORT = args.port
    WORKER_API_KEY = args.api_key
    OLLAMA_BASE_URL = args.ollama_url.rstrip("/")
    MASTER_URL = args.master_url.rstrip("/")
    WORKER_NODE_NAME = args.name

    os.environ["WORKER_HOST"] = args.host
    os.environ["WORKER_PORT"] = str(args.port)
    os.environ["WORKER_API_KEY"] = args.api_key
    os.environ["OLLAMA_BASE_URL"] = OLLAMA_BASE_URL
    if MASTER_URL:
        os.environ["MASTER_URL"] = MASTER_URL
    if WORKER_NODE_NAME:
        os.environ["WORKER_NODE_NAME"] = WORKER_NODE_NAME

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    if args.workers <= 1:
        uvicorn.run(app, host=WORKER_HOST, port=WORKER_PORT)
    else:
        uvicorn.run("worker_agent:app", host=WORKER_HOST, port=WORKER_PORT, workers=args.workers)

if __name__ == "__main__":
    main()
