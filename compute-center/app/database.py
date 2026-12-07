import sqlite3
import os
import uuid
import secrets
from datetime import datetime, timezone, timedelta
from typing import Optional

DATABASE_PATH = os.getenv("DATABASE_PATH", "data/apikeys.db")
PAYLOAD_DIR = os.getenv("PAYLOAD_DIR", "data/payloads")
TAIWAN_TZ = timezone(timedelta(hours=8))

# 單筆日誌直接存入 SQLite 的字元長度上限 (200,000 字元 ≈ 10萬~15萬 Tokens)
MAX_SQLITE_CHAR_LIMIT = 200000

def get_taiwan_now() -> datetime:
    return datetime.now(TAIWAN_TZ)

def get_taiwan_now_iso() -> str:
    return get_taiwan_now().isoformat()

def init_db():
    db_dir = os.path.dirname(DATABASE_PATH)
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)
        
    if not os.path.exists(PAYLOAD_DIR):
        os.makedirs(PAYLOAD_DIR, exist_ok=True)
        
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    cursor = conn.cursor()
    
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS api_keys (
        id TEXT PRIMARY KEY,
        key TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        is_active INTEGER DEFAULT 1,
        store_payloads INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        expires_at TIMESTAMP,
        request_count INTEGER DEFAULT 0,
        last_used_at TIMESTAMP
    )
    """)
    
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS usage_logs (
        id TEXT PRIMARY KEY,
        key_id TEXT NOT NULL,
        model TEXT,
        endpoint TEXT NOT NULL,
        prompt_tokens INTEGER DEFAULT 0,
        completion_tokens INTEGER DEFAULT 0,
        duration_ms INTEGER,
        status_code INTEGER,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        request_content TEXT,
        response_content TEXT,
        FOREIGN KEY(key_id) REFERENCES api_keys(id) ON DELETE CASCADE
    )
    """)
    
    cursor.execute("PRAGMA table_info(api_keys)")
    key_columns = [col[1] for col in cursor.fetchall()]
    if "allowed_node_ids" not in key_columns:
        cursor.execute("ALTER TABLE api_keys ADD COLUMN allowed_node_ids TEXT DEFAULT '*'")
    if "security_policy" not in key_columns:
        cursor.execute("ALTER TABLE api_keys ADD COLUMN security_policy TEXT DEFAULT ''")
    if "store_payloads" not in key_columns:
        # 舊金鑰維持既有行為；需要隱私保護的新金鑰在建立時明確關閉。
        cursor.execute("ALTER TABLE api_keys ADD COLUMN store_payloads INTEGER NOT NULL DEFAULT 1")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS cluster_nodes (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL,
        api_key TEXT NOT NULL,
        is_active INTEGER DEFAULT 1,
        status TEXT DEFAULT 'offline',
        gpu_name TEXT DEFAULT 'Unknown',
        discovered_models TEXT DEFAULT '[]',
        active_tasks INTEGER DEFAULT 0,
        last_ping_ms INTEGER DEFAULT 0,
        last_heartbeat TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        max_concurrency INTEGER DEFAULT 1,
        max_audio_concurrency INTEGER DEFAULT 2
    )
    """)

    cursor.execute("PRAGMA table_info(cluster_nodes)")
    node_columns = [col[1] for col in cursor.fetchall()]
    if "max_concurrency" not in node_columns:
        cursor.execute("ALTER TABLE cluster_nodes ADD COLUMN max_concurrency INTEGER DEFAULT 1")
        cursor.execute("UPDATE cluster_nodes SET max_concurrency = 2 WHERE UPPER(name) LIKE '%GB10%'")
    if "max_audio_concurrency" not in node_columns:
        cursor.execute("ALTER TABLE cluster_nodes ADD COLUMN max_audio_concurrency INTEGER DEFAULT 2")
        cursor.execute("UPDATE cluster_nodes SET max_audio_concurrency = 4 WHERE UPPER(name) LIKE '%GB10%'")
    if "worker_version" not in node_columns:
        cursor.execute("ALTER TABLE cluster_nodes ADD COLUMN worker_version TEXT DEFAULT ''")
    if "capabilities" not in node_columns:
        cursor.execute("ALTER TABLE cluster_nodes ADD COLUMN capabilities TEXT DEFAULT '[]'")
    if "cpu_name" not in node_columns:
        cursor.execute("ALTER TABLE cluster_nodes ADD COLUMN cpu_name TEXT DEFAULT ''")

    cursor.execute("PRAGMA table_info(usage_logs)")
    columns = [col[1] for col in cursor.fetchall()]
    if "request_content" not in columns:
        cursor.execute("ALTER TABLE usage_logs ADD COLUMN request_content TEXT")
    if "response_content" not in columns:
        cursor.execute("ALTER TABLE usage_logs ADD COLUMN response_content TEXT")
    
    conn.commit()
    conn.close()

def verify_key(key_str: str) -> dict:
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute(
        "SELECT * FROM api_keys WHERE key = ? AND is_active = 1", 
        (key_str,)
    )
    key_row = cursor.fetchone()
    conn.close()
    
    if key_row:
        if key_row["expires_at"]:
            try:
                exp_date = datetime.fromisoformat(key_row["expires_at"])
                if exp_date.tzinfo is None:
                    exp_date = exp_date.replace(tzinfo=TAIWAN_TZ)
                if get_taiwan_now() > exp_date:
                    return None
            except ValueError:
                pass
        res = dict(key_row)
        if not res.get("allowed_node_ids"):
            res["allowed_node_ids"] = "*"
        return res
    return None

def _save_large_payload(log_id: str, kind: str, content: str) -> str:
    """若長度超越 SQLite 直接儲存上限，寫入專屬檔案硬碟快取並回傳標示"""
    try:
        filename = f"{log_id}_{kind}.txt"
        filepath = os.path.join(PAYLOAD_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        total_len = len(content)
        return f"[FILE:{filename}] {content[:500]}...\n\n(已完整儲存至伺服器檔案: {filename}，共 {total_len} 字元)"
    except Exception as e:
        print(f"Error saving large payload file: {e}")
        return content[:MAX_SQLITE_CHAR_LIMIT]

def log_usage(
    key_id: str, 
    endpoint: str, 
    model: str, 
    prompt_tokens: int, 
    completion_tokens: int, 
    duration_ms: int, 
    status_code: int,
    request_content: str = None,
    response_content: str = None
):
    """記錄使用統計；金鑰可選擇完全不保存／廣播請求與回應內容。"""
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    cursor = conn.cursor()
    try:
        log_id = str(uuid.uuid4())
        now_str = get_taiwan_now_iso()
        
        # 估算 Token 保險機制
        final_prompt_tokens = prompt_tokens
        if final_prompt_tokens == 0 and request_content:
            final_prompt_tokens = max(1, len(request_content) // 3)
            
        final_completion_tokens = completion_tokens
        if final_completion_tokens == 0 and response_content and not response_content.startswith("Error"):
            final_completion_tokens = max(1, len(response_content) // 3)

        cursor.execute("SELECT name, store_payloads FROM api_keys WHERE id = ?", (key_id,))
        key_row = cursor.fetchone()
        key_name = key_row[0] if key_row else None
        store_payloads = bool(key_row[1]) if key_row else True

        # 隱私金鑰仍保留模型、狀態、耗時與 token 數；內容不進 SQLite、不寫檔、不進即時 SSE。
        req_str = request_content if store_payloads and request_content else None
        resp_str = response_content if store_payloads and response_content else None
        if req_str and len(req_str) > MAX_SQLITE_CHAR_LIMIT:
            req_str = _save_large_payload(log_id, "req", req_str)
        if resp_str and len(resp_str) > MAX_SQLITE_CHAR_LIMIT:
            resp_str = _save_large_payload(log_id, "resp", resp_str)
        
        cursor.execute(
            """
            INSERT INTO usage_logs (id, key_id, model, endpoint, prompt_tokens, completion_tokens, duration_ms, status_code, timestamp, request_content, response_content)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (log_id, key_id, model, endpoint, final_prompt_tokens, final_completion_tokens, duration_ms, status_code, now_str, req_str, resp_str)
        )
        
        cursor.execute(
            """
            UPDATE api_keys 
            SET request_count = request_count + 1, last_used_at = ? 
            WHERE id = ?
            """,
            (now_str, key_id)
        )
        
        conn.commit()

        # 廣播至在線監控視窗 (SSE)
        try:
            from .log_broadcaster import global_log_broadcaster
            global_log_broadcaster.broadcast_sync({
                "id": log_id,
                "key_id": key_id,
                "key_name": key_name,
                "model": model,
                "endpoint": endpoint,
                "prompt_tokens": final_prompt_tokens,
                "completion_tokens": final_completion_tokens,
                "duration_ms": duration_ms,
                "status_code": status_code,
                "timestamp": now_str,
                # 畫面要分得出「這把金鑰刻意不保存內容」與「這次真的沒有內容」。
                "store_payloads": 1 if store_payloads else 0,
                "request_content": (req_str[:300] + "...") if req_str and len(req_str) > 300 else req_str,
                "response_content": (resp_str[:300] + "...") if resp_str and len(resp_str) > 300 else resp_str
            })
        except Exception:
            pass

    except Exception as e:
        print(f"Error logging usage: {e}")
        conn.rollback()
    finally:
        conn.close()

def generate_api_key() -> str:
    random_hex = secrets.token_hex(20)
    return f"sk-apioff-{random_hex}"

# ----------------- 叢集節點管理 (Cluster Nodes) -----------------
def get_all_cluster_nodes() -> list:
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM cluster_nodes ORDER BY created_at ASC")
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_cluster_node(node_id: str) -> dict:
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM cluster_nodes WHERE id = ?", (node_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def add_cluster_node(
    name: str, 
    base_url: str, 
    api_key: str, 
    node_id: str = None, 
    max_concurrency: int = None, 
    max_audio_concurrency: int = None,
    worker_version: str = "",
    capabilities: str = "[]",
    cpu_name: str = ""
) -> dict:
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    cursor = conn.cursor()
    final_id = node_id or f"node-{uuid.uuid4().hex[:8]}"
    now_str = get_taiwan_now_iso()
    clean_url = base_url.rstrip("/")
    is_gb10 = "GB10" in name.upper()
    if max_concurrency is None:
        max_concurrency = 2 if is_gb10 else 1
    if max_audio_concurrency is None:
        max_audio_concurrency = 4 if is_gb10 else 2
    cursor.execute(
        """
        INSERT INTO cluster_nodes (id, name, base_url, api_key, is_active, status, gpu_name, discovered_models, active_tasks, last_ping_ms, last_heartbeat, created_at, max_concurrency, max_audio_concurrency, worker_version, capabilities, cpu_name)
        VALUES (?, ?, ?, ?, 1, 'offline', '未知', '[]', 0, 0, ?, ?, ?, ?, ?, ?, ?)
        """,
        (final_id, name, clean_url, api_key, now_str, now_str, max_concurrency, max_audio_concurrency, worker_version, capabilities, cpu_name)
    )
    conn.commit()
    conn.close()
    return get_cluster_node(final_id)

def update_cluster_node(
    node_id: str,
    name: str,
    base_url: str,
    api_key: Optional[str] = None,
    is_active: int = 1,
    max_concurrency: Optional[int] = None,
    max_audio_concurrency: Optional[int] = None,
    worker_version: Optional[str] = None,
    capabilities: Optional[str] = None,
    cpu_name: Optional[str] = None
) -> bool:
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    cursor = conn.cursor()
    clean_url = base_url.rstrip("/")
    extra_cols = []
    extra_vals = []
    if max_concurrency is not None:
        extra_cols.append("max_concurrency = ?")
        extra_vals.append(max_concurrency)
    if max_audio_concurrency is not None:
        extra_cols.append("max_audio_concurrency = ?")
        extra_vals.append(max_audio_concurrency)
    if worker_version is not None:
        extra_cols.append("worker_version = ?")
        extra_vals.append(worker_version)
    if capabilities is not None:
        extra_cols.append("capabilities = ?")
        extra_vals.append(capabilities)
    if cpu_name is not None:
        extra_cols.append("cpu_name = ?")
        extra_vals.append(cpu_name)
    extra_sql = (", " + ", ".join(extra_cols)) if extra_cols else ""

    if api_key and api_key.strip():
        params = [name, clean_url, api_key.strip(), is_active] + extra_vals + [node_id]
        cursor.execute(
            f"""
            UPDATE cluster_nodes 
            SET name = ?, base_url = ?, api_key = ?, is_active = ?{extra_sql}
            WHERE id = ?
            """,
            tuple(params)
        )
    else:
        params = [name, clean_url, is_active] + extra_vals + [node_id]
        cursor.execute(
            f"""
            UPDATE cluster_nodes 
            SET name = ?, base_url = ?, is_active = ?{extra_sql}
            WHERE id = ?
            """,
            tuple(params)
        )
    affected = cursor.rowcount
    conn.commit()
    conn.close()
    return affected > 0

def update_cluster_node_sync_info(
    node_id: str, 
    status: str, 
    gpu_name: str = None, 
    discovered_models: str = None, 
    last_ping_ms: int = 0,
    active_tasks: int = None,
    worker_version: str = None,
    capabilities: str = None,
    cpu_name: str = None
) -> bool:
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    cursor = conn.cursor()
    now_str = get_taiwan_now_iso()
    
    updates = ["status = ?", "last_ping_ms = ?", "last_heartbeat = ?"]
    params = [status, last_ping_ms, now_str]
    
    if gpu_name is not None:
        updates.append("gpu_name = ?")
        params.append(gpu_name)
    if discovered_models is not None:
        updates.append("discovered_models = ?")
        params.append(discovered_models)
    if active_tasks is not None:
        updates.append("active_tasks = ?")
        params.append(active_tasks)
    if worker_version is not None:
        updates.append("worker_version = ?")
        params.append(worker_version)
    if capabilities is not None:
        updates.append("capabilities = ?")
        params.append(capabilities)
    if cpu_name is not None:
        updates.append("cpu_name = ?")
        params.append(cpu_name)
        
    params.append(node_id)
    sql = f"UPDATE cluster_nodes SET {', '.join(updates)} WHERE id = ?"
    cursor.execute(sql, tuple(params))
    affected = cursor.rowcount
    conn.commit()
    conn.close()
    return affected > 0

def delete_cluster_node(node_id: str) -> bool:
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM cluster_nodes WHERE id = ?", (node_id,))
    affected = cursor.rowcount
    conn.commit()
    conn.close()
    return affected > 0
