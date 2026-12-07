import asyncio
import os
import json
import time
import subprocess
from typing import Dict, List, Optional, Any, Tuple
import httpx

from app.database import (
    get_all_cluster_nodes, 
    get_cluster_node, 
    update_cluster_node_sync_info
)

# 叢集配置
CLUSTER_MODE = os.getenv("CLUSTER_MODE", "master").lower() # 'master' 或 'worker'
ENABLE_LOCAL_INFERENCE = os.getenv("ENABLE_LOCAL_INFERENCE", "true").lower() in ("true", "1", "yes")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")

_LOCAL_TELEMETRY_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}


def get_system_cpu_info() -> str:
    """獲取本機真實 CPU 型號與核心數 (跨平台支援 Windows winreg / Linux /proc/cpuinfo)"""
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


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or "N/A" in s.upper() or "ERR" in s.upper():
        return None
    try:
        return float(s)
    except Exception:
        return None


def collect_local_hardware_telemetry(ttl_seconds: float = 3.0) -> dict:
    """
    輕量級本機硬體效能與溫度探測器 (含 3 秒快取保護，避免頻繁呼叫 nvidia-smi)
    回傳：gpu_temp_c, gpu_util_pct, vram_used_gb, vram_total_gb, power_draw_w, power_limit_w, telemetry_source
    """
    now = time.time()
    if _LOCAL_TELEMETRY_CACHE["data"] is not None and (now - _LOCAL_TELEMETRY_CACHE["ts"]) < ttl_seconds:
        return dict(_LOCAL_TELEMETRY_CACHE["data"])

    telemetry = {
        "gpu_temp_c": None,
        "gpu_util_pct": None,
        "vram_used_gb": None,
        "vram_total_gb": None,
        "power_draw_w": None,
        "power_limit_w": None,
        "active_vram_models": [],
        "ollama_vram_gb": None,
        "telemetry_source": "estimated",
        "sampled_at": int(now)
    }

    # 1. 嘗試透過 nvidia-smi 讀取溫度、核心負載、顯存與功耗
    try:
        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW on Windows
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
            first_line = out.splitlines()[0]
            parts = [p.strip() for p in first_line.split(",")]
            if len(parts) >= 7:
                temp_c = _safe_float(parts[1])
                util_pct = _safe_float(parts[2])
                mem_used_mb = _safe_float(parts[3])
                mem_total_mb = _safe_float(parts[4])
                pwr_draw = _safe_float(parts[5])
                pwr_limit = _safe_float(parts[6])

                if temp_c is not None:
                    telemetry["gpu_temp_c"] = int(round(temp_c))
                if util_pct is not None:
                    telemetry["gpu_util_pct"] = int(round(util_pct))
                if mem_used_mb is not None and mem_total_mb is not None and mem_total_mb > 0:
                    telemetry["vram_used_gb"] = round(mem_used_mb / 1024.0, 2)
                    telemetry["vram_total_gb"] = round(mem_total_mb / 1024.0, 2)
                if pwr_draw is not None:
                    telemetry["power_draw_w"] = round(pwr_draw, 1)
                if pwr_limit is not None:
                    telemetry["power_limit_w"] = round(pwr_limit, 1)
                telemetry["telemetry_source"] = "nvidia-smi"
    except Exception:
        pass

    # 2. 若為 Unified Memory (如 GB10) 或 nvidia-smi 未回傳顯存容量，使用 torch.cuda.mem_get_info 補齊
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

    # 3. Linux Unified Memory (/proc/meminfo) 備援
    if telemetry["vram_total_gb"] is None and os.path.exists("/proc/meminfo"):
        try:
            mem_info = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        mem_info[k.strip()] = int(v.strip().split()[0]) # kB
            total_kb = mem_info.get("MemTotal", 0)
            avail_kb = mem_info.get("MemAvailable", mem_info.get("MemFree", 0))
            if total_kb > 0:
                telemetry["vram_total_gb"] = round(total_kb / (1024 * 1024), 2)
                telemetry["vram_used_gb"] = round((total_kb - avail_kb) / (1024 * 1024), 2)
                if telemetry["telemetry_source"] == "estimated":
                    telemetry["telemetry_source"] = "unified_meminfo"
        except Exception:
            pass

    _LOCAL_TELEMETRY_CACHE["ts"] = now
    _LOCAL_TELEMETRY_CACHE["data"] = dict(telemetry)
    return telemetry

class ClusterManager:
    """
    分散式算力叢集管理器 (Master Cluster Manager)
    負責維護本地與遠端客體節點 (Worker) 的狀態、模型自動探測 (Auto-Discovery)、
    心跳健康檢查 (Heartbeat) 以及任務分流調度 (Dispatching)。
    """
    def __init__(self):
        self.nodes_cache: Dict[str, dict] = {}
        self.running: bool = False
        self._sync_task: Optional[asyncio.Task] = None
        self.active_tasks_counter: Dict[str, int] = {} # node_id -> total active count
        self.active_llm_counter: Dict[str, int] = {}   # node_id -> active LLM count
        self.active_audio_counter: Dict[str, int] = {} # node_id -> active Audio count
        self.active_llm_models_by_node: Dict[str, List[str]] = {} # node_id -> list of currently running LLM model names
        self.node_fail_counts: Dict[str, int] = {}     # node_id -> consecutive failure count

    def get_local_node_info(self) -> dict:
        """獲取主體本機節點 (Local Node) 的狀態與規格"""
        gpu_name = "CPU"
        gpu_available = False
        try:
            import torch
            if torch.cuda.is_available():
                gpu_name = torch.cuda.get_device_name(0)
                gpu_available = True
        except Exception:
            pass

        hw_telemetry = collect_local_hardware_telemetry()
        prev_local = self.nodes_cache.get("local", {})
        if prev_local.get("hardware_telemetry"):
            # 保留上一次 sync_local_models 取得的 Ollama /api/ps 駐留模型資訊
            if not hw_telemetry.get("active_vram_models") and prev_local["hardware_telemetry"].get("active_vram_models"):
                hw_telemetry["active_vram_models"] = prev_local["hardware_telemetry"]["active_vram_models"]
            if hw_telemetry.get("ollama_vram_gb") is None and prev_local["hardware_telemetry"].get("ollama_vram_gb") is not None:
                hw_telemetry["ollama_vram_gb"] = prev_local["hardware_telemetry"]["ollama_vram_gb"]

        local_node = {
            "id": "local",
            "name": f"主體本機 ({gpu_name if gpu_available else 'CPU'})",
            "base_url": "http://127.0.0.1",
            "api_key": "local-internal",
            "is_active": 1 if ENABLE_LOCAL_INFERENCE else 0,
            "status": "online" if ENABLE_LOCAL_INFERENCE else "disabled",
            "gpu_name": gpu_name,
            "cpu_name": get_system_cpu_info(),
            "discovered_models": prev_local.get("discovered_models", "[]"), # 在 sync 時自動載入
            "active_tasks": self.active_tasks_counter.get("local", 0),
            "active_llm_tasks": self.active_llm_counter.get("local", 0),
            "active_audio_tasks": self.active_audio_counter.get("local", 0),
            "max_concurrency": int(os.getenv("LOCAL_MAX_CONCURRENCY", "1")),
            "max_audio_concurrency": int(os.getenv("LOCAL_MAX_AUDIO_CONCURRENCY", "2")),
            "last_ping_ms": 0,
            "hardware_telemetry": hw_telemetry,
            "worker_version": "v5.2-master",
            "capabilities": ["llm", "embedding", "audio", "telemetry"],
            "is_local": True
        }
        self.nodes_cache["local"] = local_node
        local_node["capacity_plan"] = self.compute_node_capacity_plan(local_node)
        return local_node

    def get_node(self, node_id: str) -> Optional[dict]:
        """依據 ID 獲取節點資訊 (若為 local 則回傳 local node)"""
        if not node_id:
            return None
        if node_id == "local":
            return self.get_local_node_info()
        node = self.nodes_cache.get(node_id)
        if node:
            return node
        for n in self.list_nodes_summary():
            if n.get("id") == node_id:
                return n
        return None

    async def sync_local_models(self) -> List[str]:
        """自動探測本機 Ollama 與 Whisper 所載入的所有模型，並順道讀取本機 Ollama /api/ps 駐留顯存"""
        models = []
        if not ENABLE_LOCAL_INFERENCE:
            return models

        active_vram_models = []
        ollama_vram_gb = None

        # 1. 探測本機 Ollama LLM 模型與 /api/ps 即時駐留顯存
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                res = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
                if res.status_code == 200:
                    tags = res.json().get("models", [])
                    for m in tags:
                        m_name = m.get("name")
                        if m_name:
                            models.append(m_name)
                try:
                    res_ps = await client.get(f"{OLLAMA_BASE_URL}/api/ps")
                    if res_ps.status_code == 200:
                        ps_models = res_ps.json().get("models", [])
                        total_ps_bytes = 0
                        for pm in ps_models:
                            pm_name = pm.get("name") or pm.get("model")
                            pm_vram = pm.get("size_vram") or pm.get("size") or 0
                            total_ps_bytes += int(pm_vram)
                            if pm_name:
                                active_vram_models.append(f"{pm_name} ({round(int(pm_vram)/(1024**3), 1)}GB)")
                        ollama_vram_gb = round(total_ps_bytes / (1024 ** 3), 2)
                except Exception:
                    pass
        except Exception:
            pass

        if _LOCAL_TELEMETRY_CACHE.get("data"):
            _LOCAL_TELEMETRY_CACHE["data"]["active_vram_models"] = active_vram_models
            _LOCAL_TELEMETRY_CACHE["data"]["ollama_vram_gb"] = ollama_vram_gb

        # 2. 探測本機語音模型
        try:
            from app.whisper_service import get_audio_models
            audio_models = get_audio_models()
            for am in audio_models:
                models.append(am["id"])
        except Exception:
            # 預設支援模型保底
            models.extend(["breeze-asr-26", "whisper-1", "whisper-base", "whisper-tiny", "whisper-large-v3"])

        return sorted(list(set(models)))

    async def ping_remote_node(self, node: dict) -> dict:
        """
        向遠端客體 (Worker) 發送探測請求：
        測試連線、測量延遲 (Ping)、並自動探測該客體擁有的模型清單
        """
        base_url = node["base_url"].rstrip("/")
        api_key = node["api_key"]
        headers = {"Authorization": f"Bearer {api_key}"}

        t0 = time.time()
        discovered_models = []
        gpu_name = node.get("gpu_name") or "未知 GPU"
        cpu_name = node.get("cpu_name") or ""
        status = "offline"
        active_tasks = 0
        error_detail = ""
        worker_version = node.get("worker_version", "")
        capabilities = []
        if node.get("capabilities"):
            try:
                capabilities = json.loads(node["capabilities"]) if isinstance(node["capabilities"], str) else list(node["capabilities"])
            except Exception:
                capabilities = []

        # 保留先前已有之模型快取與狀態，防止高負載短暫超時時清空模型清單
        prev_models = []
        if node.get("discovered_models"):
            try:
                prev_models = json.loads(node["discovered_models"]) if isinstance(node["discovered_models"], str) else node["discovered_models"]
            except Exception:
                prev_models = []

        async with httpx.AsyncClient(timeout=15.0, verify=False) as client:
            try:
                # 0. 測試客體專屬 /health 健康探測與版本協商 (支援 v4.0+ Worker)
                try:
                    res_health = await client.get(f"{base_url}/health", headers=headers, timeout=5.0)
                    if res_health.status_code == 200:
                        status = "online"
                        h_data = res_health.json()
                        worker_version = h_data.get("version") or "v5.2-worker"
                        if h_data.get("cpu_name"):
                            cpu_name = h_data["cpu_name"]
                        if h_data.get("gpu_name") and h_data.get("gpu_name") != "CPU":
                            gpu_name = h_data["gpu_name"]
                        elif h_data.get("gpu_name") == "CPU" and (not gpu_name or gpu_name in ("未知", "未知 GPU")):
                            gpu_name = "CPU"
                        if h_data.get("has_whisper"):
                            capabilities.append("audio")
                        if "capabilities" in h_data and isinstance(h_data["capabilities"], list):
                            capabilities.extend(h_data["capabilities"])
                except Exception:
                    pass

                # 1. 測試探測客體 LLM 模型 (/api/tags 或 /v1/models)
                res_tags = await client.get(f"{base_url}/api/tags", headers=headers)
                if res_tags.status_code == 200:
                    status = "online"
                    capabilities.append("llm")
                    tags = res_tags.json().get("models", [])
                    for m in tags:
                        name = m.get("name")
                        if name:
                            discovered_models.append(name)
                elif res_tags.status_code in (401, 403):
                    status = "offline"
                    error_detail = f"API 金鑰驗證失敗 (HTTP {res_tags.status_code})：請確認金鑰與客體 WORKER_API_KEY 一致 (預設: sk-worker-default-secret)"
                elif res_tags.status_code == 503:
                    status = "online"
                    capabilities.append("llm")
                    error_detail = "客體 Worker 已連線，但客體本機的 Ollama 服務 (11434) 未啟動"

                # 2. 測試探測客體語音模型 (/v2/audio/models)
                res_audio = await client.get(f"{base_url}/v2/audio/models", headers=headers)
                if res_audio.status_code == 200:
                    status = "online"
                    aud_list = res_audio.json().get("models", [])
                    if aud_list:
                        capabilities.append("audio")
                        for am in aud_list:
                            discovered_models.append(am["id"])

                # 3. 嘗試讀取客體儀表板統計獲取真實 GPU 名稱、即時任務數與順風車硬體遙測 (/api/admin/stats)
                remote_telemetry = {
                    "gpu_temp_c": None,
                    "gpu_util_pct": None,
                    "vram_used_gb": None,
                    "vram_total_gb": None,
                    "power_draw_w": None,
                    "power_limit_w": None,
                    "active_vram_models": [],
                    "ollama_vram_gb": None,
                    "telemetry_source": "estimated",
                    "sampled_at": int(time.time())
                }
                try:
                    res_stats = await client.get(f"{base_url}/api/admin/stats", headers=headers)
                    if res_stats.status_code == 200:
                        s_data = res_stats.json()
                        capabilities.append("telemetry")
                        if s_data.get("cpu_name"):
                            cpu_name = s_data["cpu_name"]
                        if s_data.get("gpu_name") and s_data.get("gpu_name") != "CPU":
                            gpu_name = s_data["gpu_name"]
                        elif s_data.get("gpu_name") == "CPU" and (not gpu_name or gpu_name in ("未知", "未知 GPU")):
                            gpu_name = "CPU"
                        if s_data.get("version") and not worker_version:
                            worker_version = s_data["version"]
                        if isinstance(s_data.get("hardware_telemetry"), dict):
                            remote_telemetry.update(s_data["hardware_telemetry"])
                except Exception:
                    pass

                # 3.5 順道讀取客體 Ollama /api/ps 駐留顯存模型清單 (相容所有舊版與新版 Worker)
                try:
                    res_ps = await client.get(f"{base_url}/api/ps", headers=headers)
                    if res_ps.status_code == 200:
                        ps_models = res_ps.json().get("models", [])
                        total_ps_bytes = 0
                        active_vram_models = []
                        for pm in ps_models:
                            pm_name = pm.get("name") or pm.get("model")
                            pm_vram = pm.get("size_vram") or pm.get("size") or 0
                            total_ps_bytes += int(pm_vram)
                            if pm_name:
                                active_vram_models.append(f"{pm_name} ({round(int(pm_vram)/(1024**3), 1)}GB)")
                        remote_telemetry["active_vram_models"] = active_vram_models
                        remote_telemetry["ollama_vram_gb"] = round(total_ps_bytes / (1024 ** 3), 2)
                        if remote_telemetry.get("telemetry_source") == "estimated":
                            remote_telemetry["telemetry_source"] = "ollama_ps"
                except Exception:
                    pass

                # 4. 讀取客體當前佇列長度 (/v2/tasks)
                try:
                    res_tasks = await client.get(f"{base_url}/v2/tasks", headers=headers)
                    if res_tasks.status_code == 200:
                        t_list = res_tasks.json().get("tasks", [])
                        # 正在 running 或 queued 任務數
                        active_tasks = len([t for t in t_list if t.get("status") in ("running", "queued")])
                except Exception:
                    pass

                # 若連線成功但無任何版本資訊，自動推論標記為 v3-legacy (如舊版 Gateway/Master)
                if status == "online" and not worker_version:
                    worker_version = "v3-legacy"

            except httpx.ConnectError:
                status = "offline"
                error_detail = f"目標電腦拒絕連線 ({base_url})：請確認客體 Worker 已啟動且監聽該連接埠"
            except httpx.TimeoutException:
                status = "offline"
                error_detail = f"連線逾時 ({base_url})：請確認 IP 位址與防火牆設定"
            except Exception as e:
                status = "error"
                error_detail = f"連線異常：{str(e)}"

        # 連續失敗容錯機制 (Debounce / Resilience buffer)
        node_id = node["id"]
        if status == "online":
            self.node_fail_counts[node_id] = 0
            final_status = "online"
        else:
            current_fails = self.node_fail_counts.get(node_id, 0) + 1
            self.node_fail_counts[node_id] = current_fails
            # 若僅失敗 1 次且原先為 online，則視為高負載抖動，仍暫時維持 online 狀態
            if node_id != "test" and current_fails < 2 and node.get("status") == "online":
                final_status = "online"
            else:
                final_status = status

        ping_ms = int((time.time() - t0) * 1000) if final_status == "online" else 0
        discovered_models = sorted(list(set(discovered_models)))
        if not discovered_models and prev_models:
            discovered_models = prev_models

        if any(any(k in str(m).lower() for k in ("embed", "bge", "nomic", "minilm", "gte", "e5")) for m in discovered_models):
            capabilities.append("embedding")

        capabilities = sorted(list(set(capabilities)))

        # 同步更新回 SQLite 資料庫 (排除測試用臨時節點)
        if node_id != "test":
            update_cluster_node_sync_info(
                node_id=node["id"],
                status=final_status,
                gpu_name=gpu_name,
                discovered_models=json.dumps(discovered_models, ensure_ascii=False),
                last_ping_ms=ping_ms,
                active_tasks=active_tasks,
                worker_version=worker_version,
                capabilities=json.dumps(capabilities, ensure_ascii=False),
                cpu_name=cpu_name
            )

        res_dict = {
            "id": node["id"],
            "name": node["name"],
            "base_url": node.get("base_url", ""),
            "api_key": node.get("api_key", ""),
            "is_active": node.get("is_active", 1),
            "status": final_status,
            "gpu_name": gpu_name,
            "cpu_name": cpu_name,
            "worker_version": worker_version,
            "capabilities": capabilities,
            "last_ping_ms": ping_ms,
            "discovered_models": discovered_models,
            "active_tasks": active_tasks,
            "hardware_telemetry": remote_telemetry if 'remote_telemetry' in locals() else {},
            "error_detail": error_detail,
            "is_local": False
        }
        if node_id != "test":
            self.nodes_cache[node["id"]] = res_dict
        return res_dict

    async def sync_all_nodes(self):
        """同步並更新所有節點（本地 + 全部遠端客體）"""
        # 1. 本地節點
        local_info = self.get_local_node_info()
        local_models = await self.sync_local_models()
        local_info["discovered_models"] = local_models
        self.nodes_cache["local"] = local_info

        # 2. 遠端客體節點
        db_nodes = get_all_cluster_nodes()
        tasks = []
        for n in db_nodes:
            if n["is_active"]:
                tasks.append(self.ping_remote_node(n))
            else:
                # 節點被手動標記為停用/維護
                self.nodes_cache[n["id"]] = {
                    **n,
                    "status": "disabled",
                    "discovered_models": json.loads(n.get("discovered_models") or "[]"),
                    "active_tasks": 0
                }

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for res in results:
                if isinstance(res, dict) and "id" in res:
                    node_id = res["id"]
                    db_n = next((n for n in db_nodes if n["id"] == node_id), {})
                    self.nodes_cache[node_id] = {
                        **db_n,
                        **res,
                        "is_local": False
                    }

    def start_background_sync(self, interval_seconds: int = 25):
        """啟動定時心跳與模型同步背景任務"""
        if self.running:
            return
        self.running = True

        async def _loop():
            print(f"[Cluster Manager] 成功啟動叢集管理引擎 (同步間隔: {interval_seconds}s, 模式: {CLUSTER_MODE})")
            while self.running:
                try:
                    await self.sync_all_nodes()
                except Exception as e:
                    print(f"[Cluster Manager Sync Error] {e}")
                await asyncio.sleep(interval_seconds)

        self._sync_task = asyncio.create_task(_loop())

    async def stop_background_sync(self):
        """停止背景輪詢"""
        self.running = False
        if self._sync_task:
            self._sync_task.cancel()
            self._sync_task = None

    def compute_node_capacity_plan(self, node: dict) -> dict:
        """
        多槽位雙軌算力效能規劃引擎 (Smart Capacity Planner)
        依據硬體 GPU/Unified Memory 記憶體容量、已掛載最大 LLM 模型權重、語音模型權重、
        每槽位動態 KV Cache / Batch Activation 記憶體消耗與記憶體頻寬瓶頸，計算最佳建議槽位：
        公式：V_peak = V_sys + W_llm + (S_llm * C_kv) + W_audio + (S_audio * C_act) <= V_total
        """
        gpu_str = f"{node.get('gpu_name', '')} {node.get('name', '')}".upper()
        models = node.get("discovered_models") or []
        if isinstance(models, str):
            try:
                models = json.loads(models)
            except Exception:
                models = []

        # 1. 估算硬體總 VRAM / Unified Memory (GB) 與硬體等級
        if "GB10" in gpu_str or "GRACE BLACKWELL" in gpu_str or "DGX" in gpu_str:
            vram_total_gb = 128.0
            hw_tier = "Flagship Unified (128GB)"
            bw_max_llm_slots = 4
            sm_max_audio_slots = 4
        elif "H100" in gpu_str or "A100" in gpu_str or "H200" in gpu_str:
            vram_total_gb = 80.0
            hw_tier = "DataCenter GPU (80GB)"
            bw_max_llm_slots = 4
            sm_max_audio_slots = 4
        elif "A6000" in gpu_str or "L40" in gpu_str or "6000 ADA" in gpu_str:
            vram_total_gb = 48.0
            hw_tier = "Pro Workstation (48GB)"
            bw_max_llm_slots = 3
            sm_max_audio_slots = 4
        elif "5090" in gpu_str:
            vram_total_gb = 32.0
            hw_tier = "Enthusiast GPU (32GB)"
            bw_max_llm_slots = 2
            sm_max_audio_slots = 3
        elif "3090" in gpu_str or "4090" in gpu_str or "TITAN" in gpu_str or "A5000" in gpu_str:
            vram_total_gb = 24.0
            hw_tier = "High-End GPU (24GB)"
            bw_max_llm_slots = 2
            sm_max_audio_slots = 3
        elif "4080" in gpu_str or "4070 TI SUPER" in gpu_str or "4060 TI" in gpu_str or "A4000" in gpu_str or "5080" in gpu_str or "5070 TI" in gpu_str:
            vram_total_gb = 16.0
            hw_tier = "Mid-High GPU (16GB)"
            bw_max_llm_slots = 1
            sm_max_audio_slots = 2
        elif "3060" in gpu_str or "4070" in gpu_str or "3080 TI" in gpu_str or "5070" in gpu_str:
            vram_total_gb = 12.0
            hw_tier = "Mainstream GPU (12GB)"
            bw_max_llm_slots = 1
            sm_max_audio_slots = 2
        elif "CPU" in gpu_str and not any(k in gpu_str for k in ("RTX", "GTX", "NVIDIA", "GB10", "CUDA")):
            vram_total_gb = 16.0
            hw_tier = "CPU Host Memory"
            bw_max_llm_slots = 1
            sm_max_audio_slots = 1
        else:
            vram_total_gb = 16.0
            hw_tier = "Standard GPU (預估 16GB)"
            bw_max_llm_slots = 1
            sm_max_audio_slots = 2

        # 1.5 若節點已有實測硬體遙測 (nvidia-smi / torch.cuda / unified_meminfo)，優先採用實測總顯存容量
        hw_tel = node.get("hardware_telemetry") or {}
        is_real_vram = False
        real_total = hw_tel.get("vram_total_gb")
        if real_total and float(real_total) >= 2.0:
            vram_total_gb = round(float(real_total), 1)
            is_real_vram = True

        # 2. 掃描節點已載入之最大 LLM 模型權重 W_llm (GB, Q4_K_M / FP16 估算)
        largest_llm_name = "7B/8B 標準模型"
        w_llm_gb = 5.5
        for m in models:
            ml = str(m).lower()
            if any(x in ml for x in ("whisper", "breeze-asr")):
                continue
            if any(x in ml for x in ("70b", "72b", "67b", "deepseek-r1:70b")):
                if 42.0 > w_llm_gb:
                    w_llm_gb = 42.0
                    largest_llm_name = f"{m} (~42GB)"
            elif any(x in ml for x in ("32b", "34b", "27b", "30b")):
                if 19.0 > w_llm_gb:
                    w_llm_gb = 19.0
                    largest_llm_name = f"{m} (~19GB)"
            elif any(x in ml for x in ("13b", "14b", "12b", "20b", "gpt-oss:20b")):
                if 11.5 > w_llm_gb:
                    w_llm_gb = 11.5
                    largest_llm_name = f"{m} (~11.5GB)"
            elif any(x in ml for x in ("7b", "8b", "9b", "llama3", "qwen")):
                if 5.5 >= w_llm_gb:
                    w_llm_gb = 5.5
                    largest_llm_name = f"{m} (~5.5GB)"

        # 3. 語音模型靜態權重 W_audio 與每槽位動態開銷
        w_audio_gb = 3.1        # Breeze-ASR-26 / Whisper-large-v3 (FP16) 常駐權重
        c_kv_per_llm = 2.0      # 每個並行 LLM 槽位之 KV Cache (8K context) 與緩衝
        c_act_per_audio = 1.0   # 每個並行 Audio 槽位之 FP16 batch_size=16 Mel/Decoder Activation
        v_sys_gb = round(max(1.5, vram_total_gb * 0.08), 1)

        # 4. 依據可用餘裕記憶體與頻寬/SM 上限推算最佳槽位
        avail_for_slots = vram_total_gb - v_sys_gb - w_llm_gb - w_audio_gb
        if avail_for_slots <= 2.5:
            # 記憶體緊繃：保底 1 LLM + 1~2 Audio (視是否 >= 12GB)
            rec_llm = 1
            rec_audio = 2 if vram_total_gb >= 12.0 else 1
        else:
            # 優先保障語音至少 2 槽 (長短音檔隔離，消除 HoL 阻塞)，再分配 LLM 與額外語音槽
            rec_audio = min(sm_max_audio_slots, max(2, int((avail_for_slots * 0.45) // c_act_per_audio)))
            rem_after_audio = avail_for_slots - (rec_audio * c_act_per_audio)
            rec_llm = min(bw_max_llm_slots, max(1, int(rem_after_audio // c_kv_per_llm)))

        cur_llm = int(node.get("max_concurrency") or rec_llm)
        cur_audio = int(node.get("max_audio_concurrency") or rec_audio)

        est_peak_vram_gb = round(
            v_sys_gb + w_llm_gb + (cur_llm * c_kv_per_llm) + w_audio_gb + (cur_audio * c_act_per_audio),
            1
        )
        rec_peak_vram_gb = round(
            v_sys_gb + w_llm_gb + (rec_llm * c_kv_per_llm) + w_audio_gb + (rec_audio * c_act_per_audio),
            1
        )
        vram_util_pct = min(100, int(round((est_peak_vram_gb / max(1.0, vram_total_gb)) * 100)))

        # 5. 模型量級自適應彈性槽位 (Elastic Dynamic Slots) 預估
        nid = node.get("id", "local")
        slots_small = self.get_dynamic_llm_slots(nid, "qwen2.5:3b", node=node)
        slots_std = self.get_dynamic_llm_slots(nid, "llama3:8b", node=node)
        slots_large = self.get_dynamic_llm_slots(nid, "qwen2.5:32b", node=node)
        elastic_slots_desc = f"1B~3B: {slots_small}槽 ｜ 7B~8B: {slots_std}槽 ｜ 27B~32B: {slots_large}槽"

        vram_source_label = "實測顯存" if is_real_vram else "型號推估"
        rationale = (
            f"硬體判定為 {hw_tier} ({vram_source_label} {vram_total_gb:.1f}GB)，常駐最大模型 {largest_llm_name} + 語音權重 ({w_audio_gb}GB) + 系統保留 ({v_sys_gb}GB)。"
            f"支援【量級彈性槽位】：{elastic_slots_desc}。"
            f"建議基準配置 LLM {rec_llm} 槽 ＋ 語音 {rec_audio} 槽 (預估滿載峰值 {rec_peak_vram_gb}GB / {vram_total_gb:.1f}GB)。"
        )

        return {
            "hw_tier": hw_tier,
            "vram_total_gb": vram_total_gb,
            "is_real_vram": is_real_vram,
            "vram_used_gb": hw_tel.get("vram_used_gb"),
            "ollama_vram_gb": hw_tel.get("ollama_vram_gb"),
            "sys_reserve_gb": v_sys_gb,
            "largest_llm_name": largest_llm_name,
            "llm_weight_gb": w_llm_gb,
            "audio_weight_gb": w_audio_gb,
            "kv_per_llm_slot_gb": c_kv_per_llm,
            "act_per_audio_slot_gb": c_act_per_audio,
            "recommended_llm_slots": rec_llm,
            "recommended_audio_slots": rec_audio,
            "est_peak_vram_gb": est_peak_vram_gb,
            "rec_peak_vram_gb": rec_peak_vram_gb,
            "vram_utilization_pct": vram_util_pct,
            "elastic_slots_desc": elastic_slots_desc,
            "slots_small": slots_small,
            "slots_std": slots_std,
            "slots_large": slots_large,
            "rationale": rationale
        }

    def list_nodes_summary(self) -> List[dict]:
        """輸出包含本地與全部客體的即時規格、模型與在線狀態摘要"""
        # 1. 本地節點
        all_nodes = []
        if "local" in self.nodes_cache:
            local_n = self.nodes_cache["local"]
            prev_tel = local_n.get("hardware_telemetry") or {}
            fresh_tel = collect_local_hardware_telemetry()
            if not fresh_tel.get("active_vram_models") and prev_tel.get("active_vram_models"):
                fresh_tel["active_vram_models"] = prev_tel["active_vram_models"]
            if fresh_tel.get("ollama_vram_gb") is None and prev_tel.get("ollama_vram_gb") is not None:
                fresh_tel["ollama_vram_gb"] = prev_tel["ollama_vram_gb"]
            local_n["hardware_telemetry"] = fresh_tel
            local_n["active_tasks"] = self.active_tasks_counter.get("local", 0)
            local_n["active_llm_tasks"] = self.active_llm_counter.get("local", 0)
            local_n["active_audio_tasks"] = self.active_audio_counter.get("local", 0)
            local_n["capacity_plan"] = self.compute_node_capacity_plan(local_n)
            all_nodes.append(local_n)
        else:
            all_nodes.append(self.get_local_node_info())

        # 2. 自動同步資料庫中新註冊或編輯的節點至快取
        try:
            db_nodes = get_all_cluster_nodes()
            db_ids = set()
            for n in db_nodes:
                nid = n["id"]
                db_ids.add(nid)
                is_gb10 = "GB10" in str(n.get("name", "")).upper() or "GB10" in str(n.get("gpu_name", "")).upper()
                default_llm_c = 2 if is_gb10 else 1
                default_aud_c = 4 if is_gb10 else 2
                if nid not in self.nodes_cache:
                    m_list = []
                    try:
                        m_list = json.loads(n.get("discovered_models") or "[]")
                    except Exception:
                        pass
                    caps_list = []
                    try:
                        caps_list = json.loads(n.get("capabilities") or "[]")
                    except Exception:
                        pass
                    self.nodes_cache[nid] = {
                        **n,
                        "worker_version": n.get("worker_version", ""),
                        "capabilities": caps_list,
                        "cpu_name": n.get("cpu_name", ""),
                        "max_concurrency": n.get("max_concurrency") or default_llm_c,
                        "max_audio_concurrency": n.get("max_audio_concurrency") or default_aud_c,
                        "discovered_models": m_list,
                        "is_local": False
                    }
                else:
                    # 保留即時 status/ping，但同步 DB 的 name, base_url, api_key, is_active, max_concurrency, max_audio_concurrency, worker_version, capabilities, cpu_name
                    self.nodes_cache[nid]["name"] = n["name"]
                    self.nodes_cache[nid]["base_url"] = n["base_url"]
                    self.nodes_cache[nid]["api_key"] = n["api_key"]
                    self.nodes_cache[nid]["is_active"] = n["is_active"]
                    if n.get("gpu_name") and n["gpu_name"] != "未知 GPU" and n["gpu_name"] != "未知":
                        self.nodes_cache[nid]["gpu_name"] = n["gpu_name"]
                    if n.get("cpu_name"):
                        self.nodes_cache[nid]["cpu_name"] = n["cpu_name"]
                    if n.get("worker_version"):
                        self.nodes_cache[nid]["worker_version"] = n["worker_version"]
                    if n.get("capabilities"):
                        try:
                            self.nodes_cache[nid]["capabilities"] = json.loads(n["capabilities"])
                        except Exception:
                            pass
                    self.nodes_cache[nid]["max_concurrency"] = n.get("max_concurrency") or default_llm_c
                    self.nodes_cache[nid]["max_audio_concurrency"] = n.get("max_audio_concurrency") or default_aud_c
                    self.nodes_cache[nid]["active_llm_tasks"] = self.active_llm_counter.get(nid, 0)
                    self.nodes_cache[nid]["active_audio_tasks"] = self.active_audio_counter.get(nid, 0)
                self.nodes_cache[nid]["capacity_plan"] = self.compute_node_capacity_plan(self.nodes_cache[nid])

            # 清除已被刪除的快取節點
            for cached_id in list(self.nodes_cache.keys()):
                if cached_id != "local" and cached_id not in db_ids:
                    self.nodes_cache.pop(cached_id, None)
        except Exception as e:
            print(f"[Cluster Manager] list_nodes_summary DB 同步異常: {e}")

        for nid, n in self.nodes_cache.items():
            if nid != "local":
                all_nodes.append(n)
                
        return all_nodes

    def resolve_security_policy(self, key_info: Optional[dict], security_level: Optional[int]) -> Tuple[Optional[List[str]], Optional[List[str]]]:
        """
        解析 Key 之機密等級分流矩陣：
        回傳 (allowed_node_ids_list, preferred_node_ids_list)
        """
        if not key_info:
            return None, None
            
        policy_str = key_info.get("security_policy")
        if not policy_str:
            return None, None
            
        try:
            policy = json.loads(policy_str) if isinstance(policy_str, str) else policy_str
            matrix = policy.get("matrix", {})
            level_key = str(security_level if security_level is not None else policy.get("default_level", 5))
            level_rule = matrix.get(level_key)
            if level_rule:
                allowed = level_rule.get("allowed_nodes", ["*"])
                preferred = level_rule.get("preferred_nodes", [])
                allowed_list = None if "*" in allowed else allowed
                return allowed_list, preferred
        except Exception as e:
            print(f"[Cluster Manager] 解析 security_policy 失敗: {e}")
            
        return None, None

    def get_node_max_concurrency(self, node_id: str, task_type: str = "llm") -> int:
        """
        取得指定節點在特定任務軌道 (llm / audio) 的最大允許平行槽位數：
        - task_type == "audio": 讀取 max_audio_concurrency (GB10 預設 4 槽，一般節點預設 2 槽)
        - task_type == "llm": 讀取 max_concurrency (GB10 預設 2 槽，一般節點預設 1 槽)
        """
        node = self.nodes_cache.get(node_id)
        is_gb10 = bool(node and ("GB10" in str(node.get("name", "")).upper() or "GB10" in str(node.get("gpu_name", "")).upper()))
        if task_type == "audio":
            if node and node.get("max_audio_concurrency"):
                return max(1, int(node["max_audio_concurrency"]))
            if is_gb10:
                return 4
            if node_id == "local":
                return int(os.getenv("LOCAL_MAX_AUDIO_CONCURRENCY", "2"))
            return 2
        else:
            if node and node.get("max_concurrency"):
                return max(1, int(node["max_concurrency"]))
            if is_gb10:
                return 2
            if node_id == "local":
                return int(os.getenv("LOCAL_MAX_CONCURRENCY", "1"))
            return 1

    def get_track_load(self, node_id: str, task_type: str = "llm") -> int:
        if task_type == "audio":
            return self.active_audio_counter.get(node_id, 0)
        return self.active_llm_counter.get(node_id, 0)

    def estimate_single_llm_weight_gb(self, model_name: Optional[str]) -> float:
        """根據模型名稱估算單顆 LLM 靜態權重顯存佔用 (GB)"""
        if not model_name:
            return 5.5
        ml = str(model_name).lower()
        if any(x in ml for x in ("embed", "bge", "nomic", "minilm")):
            return 0.5
        if any(x in ml for x in ("70b", "72b", "67b", "deepseek-r1:70b")):
            return 42.0
        if any(x in ml for x in ("32b", "34b", "27b", "30b", "26b")):
            return 19.0
        if any(x in ml for x in ("13b", "14b", "12b", "20b", "gpt-oss:20b")):
            return 11.5
        if any(x in ml for x in ("3b", "1.5b", "1b", "2b", "mini", "tiny")):
            return 2.5
        return 5.5

    def get_dynamic_llm_slots(self, node_id: str, model_name: Optional[str] = None, node: Optional[dict] = None) -> int:
        """
        自適應模型量級彈性槽位 (Adaptive Elastic Dynamic Slots):
        - 小模型 (1B~3B): 權重僅 ~2GB，顯存充裕，自動擴展至 3~8 通道，吞吐量翻倍！
        - 主流模型 (7B~9B): 權重 ~5.5GB，自動維持 2~6 通道，兼顧速度與顯存
        - 中大模型 (14B~32B): 權重 11.5G~19GB，自動收縮至 1~3 通道防爆
        - 旗艦模型 (70B+): 權重 42GB+，消費卡 0 通道拒載，GB10 (128GB) 收縮為 2 通道
        """
        if node is None:
            node = self.nodes_cache.get(node_id) or {}
        cp = node.get("capacity_plan") or {}
        v_total = float(cp.get("vram_total_gb") or (node.get("hardware_telemetry", {}).get("vram_total_gb") or 16.0))
        v_sys = float(cp.get("sys_reserve_gb") or max(1.5, round(v_total * 0.08, 1)))
        w_audio = 3.1
        w_model = self.estimate_single_llm_weight_gb(model_name)

        # 基礎硬體頻寬與架構上限 (避免超過 SM 飽和點反倒降低每字生成速度)
        if v_total >= 100.0:    # GB10 (128GB 統一記憶體)
            if w_model <= 3.0:
                hw_max = 8      # 1B~3B 超輕量模型：自動擴展至 8 通道
            elif w_model <= 8.5:
                hw_max = 6      # 7B~8B 標準模型：自動擴展至 6 通道
            elif w_model <= 20.0:
                hw_max = 3      # 14B~32B 中大模型：收斂至 3 通道
            else:
                hw_max = 2      # 70B 超大模型：收斂至 2 通道
        elif v_total >= 24.0:   # RTX 3090 / 4090 / 5090 (24GB~32GB)
            if w_model <= 3.0:
                hw_max = 5      # 1B~3B：自動擴展至 5 通道
            elif w_model <= 8.5:
                hw_max = 3      # 7B~8B：可支援 3 通道
            elif w_model <= 14.0:
                hw_max = 2      # 14B：支援 2 通道
            else:
                hw_max = 1      # 26B~32B：自動收縮為 1 通道 (嚴防 OOM 與頻寬死鎖)
        elif v_total >= 16.0:   # 16GB 卡 (RTX 4080 / 4070TiS)
            if w_model <= 3.0:
                hw_max = 4      # 1B~3B：擴展至 4 通道
            elif w_model <= 8.5:
                hw_max = 2      # 7B~8B：支援 2 通道
            else:
                hw_max = 1      # 14B+：收縮為 1 通道
        else:                   # 12GB 卡 (RTX 3060 / 4070)
            if w_model <= 3.0:
                hw_max = 3      # 1B~3B：擴展至 3 通道
            else:
                hw_max = 1      # 7B+：嚴格 1 通道

        # 顯存安全純 KV Cache 計算 (1B~3B 每槽約 0.8GB，7B~8B 約 1.5GB，大模型約 2.0GB)
        c_kv = 0.8 if w_model <= 3.0 else (1.5 if w_model <= 8.5 else 2.0)
        avail = v_total - v_sys - w_audio - w_model
        if avail <= 0.5:
            return 1
        vram_slots = 1 + int(avail // c_kv)
        return max(1, min(hw_max, vram_slots))

    def is_model_warm_on_node(self, node: dict, model_name: Optional[str]) -> bool:
        """檢查指定 LLM 模型是否已經常駐於該節點顯存中 (Warm-Loaded) 或正在執行中"""
        if not model_name:
            return False
        target = model_name.lower().strip()
        target_base = target.split(":")[0]
        nid = node.get("id", "")

        # 1. 檢查目前正在執行中的任務模型
        running_list = self.active_llm_models_by_node.get(nid, [])
        for rm in running_list:
            rm_l = rm.lower().strip()
            if rm_l == target or rm_l.split(":")[0] == target_base:
                return True

        # 2. 檢查 Ollama /api/ps 實測常駐顯存清單
        tel = node.get("hardware_telemetry") or {}
        for vm in (tel.get("active_vram_models") or []):
            vm_name = str(vm).split("(")[0].strip().lower()
            if vm_name == target or vm_name.split(":")[0] == target_base:
                return True
        return False

    def can_accommodate_llm_model(self, node_id: str, model_name: Optional[str] = None) -> Tuple[bool, str]:
        """
        多通道 LLM 動態顯存預算守門員 (Cross-Model Dynamic VRAM Budget Guard)：
        1. 若節點無執行中 LLM (Slot #1)：只要未達槽位上限，直接放行。
        2. 若節點已有執行中 LLM (Slot #2+)：
           - 【同模型 Continuous Batching】：共用同一份模型權重 (Delta W = 0GB)，僅需 +2GB KV Cache，直接放行平行生成！
           - 【異模型雙載評估】：試算 (已執行模型權重 + 新模型權重 + 語音保底 + KV Cache) 是否 <= 節點總顯存 V_total：
             * 若顯存充裕 (如 GB10 128GB 跑 26B + 8B)：放行雙模同時平行！
             * 若顯存不足 (如 24GB 跑 26B + 14B，或兩顆超大模型會導致 OOM/CPU Offload/模型反覆抽換抖動)：
               啟動防爆鎖，暫緩進入第 2 槽，等待槽位 #1 釋放或分流至其他子機！
        """
        cur_load = self.get_track_load(node_id, "llm")
        dynamic_slots = self.get_dynamic_llm_slots(node_id, model_name)
        if cur_load >= dynamic_slots:
            if dynamic_slots == 1:
                return False, f"彈性槽位守門：大模型 ({model_name or '大模型'}) 需獨佔顯存頻寬，已動態收縮為單槽 ({cur_load}/{dynamic_slots} 槽)，暫緩排隊"
            return False, f"LLM 動態彈性槽位已滿 ({cur_load}/{dynamic_slots} 槽，{model_name or '模型'} 量級限制)"

        running_models = self.active_llm_models_by_node.get(node_id, [])
        if cur_load == 0 or not running_models or not model_name:
            return True, f"首槽直接放行 (當前量級上限: {dynamic_slots} 槽)"

        req_norm = model_name.lower().strip()
        req_base = req_norm.split(":")[0]
        same_model = any(
            m.lower().strip() == req_norm or m.lower().strip().split(":")[0] == req_base
            for m in running_models
        )

        node = self.nodes_cache.get(node_id) or {}
        cp = node.get("capacity_plan") or {}
        v_total = float(cp.get("vram_total_gb") or (node.get("hardware_telemetry", {}).get("vram_total_gb") or 16.0))
        v_sys = float(cp.get("sys_reserve_gb") or max(1.5, round(v_total * 0.08, 1)))
        w_audio = 3.1
        active_aud = self.get_track_load(node_id, "audio")

        # 計算目前唯一載入的模型集合
        unique_models = []
        for m in running_models:
            mb = m.lower().strip().split(":")[0]
            if not any(u.lower().strip().split(":")[0] == mb for u in unique_models):
                unique_models.append(m)

        if same_model:
            # 同模型共享權重，僅需多 +2GB KV Cache
            w_models_sum = sum(self.estimate_single_llm_weight_gb(m) for m in unique_models)
            v_req = round(v_sys + w_audio + w_models_sum + ((cur_load + 1) * 2.0) + (active_aud * 1.0), 1)
            return True, f"同模型權重共享 (連續批次併發 第 {cur_load + 1}/{dynamic_slots} 槽，僅需 +KV Cache，預估總顯存 {v_req}GB/{v_total:.0f}GB)"

        # 異模型：需同時載入多份不同模型權重
        w_models_sum = sum(self.estimate_single_llm_weight_gb(m) for m in unique_models) + self.estimate_single_llm_weight_gb(model_name)
        v_req = round(v_sys + w_audio + w_models_sum + ((cur_load + 1) * 2.0) + ( max(1, active_aud) * 1.0), 1)
        if v_req <= v_total:
            return True, f"異模型雙載顯存充裕 ({running_models[0]} + {model_name} 預估 {v_req}GB <= {v_total:.0f}GB)"
        else:
            return (
                False,
                f"顯存防爆保護：該機正執行 {running_models[0]}，若同時載入異模型 {model_name} 需 {v_req}GB > {v_total:.0f}GB，暫緩等待前序釋放"
            )

    def node_supports_task(self, node: dict, task_type: str) -> bool:
        """嚴格驗證節點是否具備執行該任務軌道 (llm 或 audio) 的硬體/模組能力"""
        if not node:
            return False
            
        caps = node.get("capabilities", [])
        if isinstance(caps, str):
            try:
                caps = json.loads(caps)
            except Exception:
                caps = []
        if not isinstance(caps, list):
            caps = []

        if task_type == "audio":
            if "audio" in caps:
                return True
            if bool(node.get("has_whisper")):
                return True
            if bool(node.get("is_local")):
                return True
            models = node.get("discovered_models", [])
            if isinstance(models, str):
                try:
                    models = json.loads(models)
                except Exception:
                    models = []
            if isinstance(models, list):
                if any(str(m).lower().startswith("whisper") or str(m).lower().startswith("breeze") for m in models):
                    return True
            return False

        elif task_type in ("llm", "embedding"):
            if "embedding" in caps or "llm" in caps:
                return True
            models = node.get("discovered_models", [])
            if isinstance(models, str):
                try:
                    models = json.loads(models)
                except Exception:
                    models = []
            if isinstance(models, list):
                if any(not str(m).lower().startswith("whisper") and not str(m).lower().startswith("breeze") for m in models):
                    return True
            if bool(node.get("is_local")):
                return True
            return False

        return True

    def has_free_slot(self, node_id: str, task_type: str = "llm", model_name: Optional[str] = None) -> bool:
        node = self.nodes_cache.get(node_id)
        if node and not self.node_supports_task(node, task_type):
            return False
        if task_type == "audio":
            return self.get_track_load(node_id, "audio") < self.get_node_max_concurrency(node_id, "audio")
        ok, _ = self.can_accommodate_llm_model(node_id, model_name)
        return ok

    def select_best_node(
        self, 
        model_name: Optional[str], 
        task_type: str, 
        allowed_node_ids: str = "*",
        target_node_id: Optional[str] = None,
        security_level: Optional[int] = None,
        key_info: Optional[dict] = None,
        only_available_slot: bool = False
    ) -> Optional[dict]:
        """
        核心分流與排程決策演算法 (v4.0 分軌與延遲選機版)：
        根據 Client API Key 授權限制 (Master ACL)、機密等級矩陣 (嚴格交集)、目標機台指定、請求模型名稱與各機「同軌道負載」，
        挑選出最合適的運算節點 (Local、3090、3060 或是 GB10)。
        若 only_available_slot=True，則僅回傳當下在該軌道 (LLM 或 Audio) 仍有空位可立即執行的節點。
        """
        # 1. 目標機台強制指定 (例如在 WebUI 對話測試台手動指定 GB10 或 3090)
        target_override = target_node_id.strip() if target_node_id and target_node_id.strip() and target_node_id.strip() != "auto" else None

        # 2. 解析金鑰 Master ACL (最高邊界，未被授權者絕對禁止)
        master_acl = None
        if allowed_node_ids and allowed_node_ids != "*":
            try:
                master_acl = set(json.loads(allowed_node_ids))
            except Exception:
                master_acl = set(s.strip() for s in allowed_node_ids.split(",") if s.strip())

        # 3. 解析機密等級矩陣 (若有配置)
        matrix_allowed, preferred_nodes = self.resolve_security_policy(key_info, security_level)

        # 4. 嚴格邊界判定：計算最終合法候選節點 (Master ACL 與 Matrix Allowed 取交集)
        allowed_list = None
        if master_acl is not None and matrix_allowed is not None:
            allowed_list = list(master_acl.intersection(set(matrix_allowed)))
        elif master_acl is not None:
            allowed_list = list(master_acl)
        elif matrix_allowed is not None:
            allowed_list = matrix_allowed
        else:
            allowed_list = None

        candidates = []
        all_nodes = self.list_nodes_summary()

        for node in all_nodes:
            if node.get("status") != "online" or not node.get("is_active"):
                continue

            # 嚴格校驗任務能力：該節點必須具備該任務類型 (llm / audio) 的運算模組能力！
            # 即使手動指定了 target_override，若該節點根本不具備音訊能力 (如純 LLM 的 3090)，絕不可硬派！
            if not self.node_supports_task(node, task_type):
                continue

            if target_override and node["id"] != target_override:
                continue

            if allowed_list is not None and node["id"] not in allowed_list:
                continue

            if only_available_slot and not self.has_free_slot(node["id"], task_type, model_name):
                continue

            models = node.get("discovered_models", [])
            if isinstance(models, str):
                try:
                    models = json.loads(models)
                except Exception:
                    models = []

            match_score = 99
            if model_name:
                pure_model = model_name.split(":")[0] if ":" in model_name else model_name
                lower_models = [m.lower() for m in models]
                lower_base_models = [m.split(":")[0].lower() for m in models]
                
                if model_name.lower() in lower_models or f"{model_name.lower()}:latest" in lower_models:
                    match_score = 0
                elif task_type == "audio" and any(pure_model.lower() in m for m in lower_models):
                    match_score = 0
                elif pure_model.lower() in lower_models or pure_model.lower() in lower_base_models:
                    match_score = 1
                elif node.get("is_local", False) and task_type == "audio":
                    match_score = 1
                elif target_override and node["id"] == target_override:
                    match_score = 2
            else:
                match_score = 0

            is_preferred = 0 if (preferred_nodes and node["id"] in preferred_nodes) else 1

            if match_score < 99:
                node_with_score = dict(node)
                node_with_score["_match_score"] = match_score
                node_with_score["_is_preferred"] = is_preferred
                candidates.append(node_with_score)

        # 若沒有完全符合或前綴匹配的節點，但有在線節點，僅挑選具備對應任務能力 (LLM 或 Audio) 的授權在線節點作為備選 (score 2)
        if not candidates and not target_override:
            for node in all_nodes:
                if node.get("status") == "online" and node.get("is_active"):
                    if not self.node_supports_task(node, task_type):
                        continue
                    if allowed_list is None or node["id"] in allowed_list:
                        if only_available_slot and not self.has_free_slot(node["id"], task_type, model_name):
                            continue
                        node_with_score = dict(node)
                        node_with_score["_match_score"] = 2
                        node_with_score["_is_preferred"] = 1
                        candidates.append(node_with_score)

        if not candidates:
            return None

        # 2. 負載平衡決策 (Dual-Track + Hot-Model Affinity + Dynamic VRAM Guard)
        # 排序指標：匹配度最高 (_match_score 最低) -> 該任務軌道(含異模型顯存守門)是否有空位 -> 偏好節點優先 -> 熱模型已常駐顯存優先 (免重載) -> 同軌道執行中任務數最少 -> 總任務數最少 -> 本地節點優先 -> 延遲最低
        def sort_key(n):
            nid = n["id"]
            score = n.get("_match_score", 99)
            has_slot = 0 if self.has_free_slot(nid, task_type, model_name) else 1
            pref = n.get("_is_preferred", 1)
            is_warm = 0 if (task_type == "llm" and self.is_model_warm_on_node(n, model_name)) else 1
            track_load = self.get_track_load(nid, task_type)
            total_load = self.active_tasks_counter.get(nid, n.get("active_tasks", 0))
            is_local = 0 if n.get("is_local") else 1
            ping = n.get("last_ping_ms", 9999)
            return (score, has_slot, pref, is_warm, track_load, total_load, is_local, ping)

        candidates.sort(key=sort_key)
        return candidates[0]

    def increment_task(self, node_id: str, task_type: str = "llm", model_name: Optional[str] = None):
        if task_type == "audio":
            self.active_audio_counter[node_id] = self.active_audio_counter.get(node_id, 0) + 1
        else:
            self.active_llm_counter[node_id] = self.active_llm_counter.get(node_id, 0) + 1
            if model_name:
                self.active_llm_models_by_node.setdefault(node_id, []).append(str(model_name))
        total = self.active_llm_counter.get(node_id, 0) + self.active_audio_counter.get(node_id, 0)
        self.active_tasks_counter[node_id] = total
        if node_id in self.nodes_cache:
            self.nodes_cache[node_id]["active_tasks"] = total
            self.nodes_cache[node_id]["active_llm_tasks"] = self.active_llm_counter.get(node_id, 0)
            self.nodes_cache[node_id]["active_audio_tasks"] = self.active_audio_counter.get(node_id, 0)
            self.nodes_cache[node_id]["active_llm_models"] = list(self.active_llm_models_by_node.get(node_id, []))

    def decrement_task(self, node_id: str, task_type: str = "llm", model_name: Optional[str] = None):
        if task_type == "audio":
            self.active_audio_counter[node_id] = max(0, self.active_audio_counter.get(node_id, 0) - 1)
        else:
            self.active_llm_counter[node_id] = max(0, self.active_llm_counter.get(node_id, 0) - 1)
            if model_name and node_id in self.active_llm_models_by_node:
                try:
                    self.active_llm_models_by_node[node_id].remove(str(model_name))
                except ValueError:
                    if self.active_llm_models_by_node[node_id]:
                        self.active_llm_models_by_node[node_id].pop(0)
            if self.active_llm_counter.get(node_id, 0) == 0:
                self.active_llm_models_by_node[node_id] = []
        total = self.active_llm_counter.get(node_id, 0) + self.active_audio_counter.get(node_id, 0)
        self.active_tasks_counter[node_id] = total
        if node_id in self.nodes_cache:
            self.nodes_cache[node_id]["active_tasks"] = total
            self.nodes_cache[node_id]["active_llm_tasks"] = self.active_llm_counter.get(node_id, 0)
            self.nodes_cache[node_id]["active_audio_tasks"] = self.active_audio_counter.get(node_id, 0)
            self.nodes_cache[node_id]["active_llm_models"] = list(self.active_llm_models_by_node.get(node_id, []))

# 全域單例
global_cluster_manager = ClusterManager()
