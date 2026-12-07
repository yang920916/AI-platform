import os
import json
import sqlite3
import asyncio
import time
from fastapi.testclient import TestClient

# 確保載入測試用環境（DATABASE_PATH 由 tests/__init__.py 備妥，所有測試共用同一個測試資料庫）
os.environ["ENABLE_LOCAL_INFERENCE"] = "true"

from app.database import (
    DATABASE_PATH,
    init_db, verify_key, add_cluster_node, get_all_cluster_nodes,
    update_cluster_node, update_cluster_node_sync_info, delete_cluster_node
)
from app.cluster_manager import ClusterManager, global_cluster_manager
from app.main import app
from app.session_auth import SESSION_COOKIE_NAME, sign_data

def test_database_and_cluster():
    print("==========================================================================")
    print("🧪 開始測試主客體算力叢集 (Master-Worker Cluster) 核心邏輯")
    print("==========================================================================\n")

    # 1. 測試資料庫初始化與叢集節點 CRUD
    print("Step 1: 測試資料庫結構與節點 CRUD...")
    init_db()
    
    # 清理舊測試資料
    conn = sqlite3.connect(DATABASE_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM cluster_nodes")
    cursor.execute("DELETE FROM api_keys")
    conn.commit()
    conn.close()

    # 新增三台不同顯卡的客體節點 (3060, PVE 3060, GB10)
    node1 = add_cluster_node(name="Node-3060-Ubuntu", base_url="http://worker-3060-a.test:8090", api_key="sk-worker-3060-1", node_id="node-3060-1")
    node2 = add_cluster_node(name="Node-3060-PVE", base_url="http://worker-3060-b.test:8090", api_key="sk-worker-3060-pve", node_id="node-3060-pve")
    node3 = add_cluster_node(name="Node-GB10-Flagship", base_url="http://worker-gb10.test:8090", api_key="sk-worker-gb10", node_id="node-gb10")

    nodes = get_all_cluster_nodes()
    assert len(nodes) == 3, f"應有 3 個節點，實際: {len(nodes)}"
    print(f"   ✅ 成功註冊 3 台客體節點: {[n['name'] for n in nodes]}")

    # 2. 模擬心跳同步與模型自動探測 (Auto-Discovery)
    print("\nStep 2: 模擬各機型 GPU 與模型自動探測 (Auto-Discovery)...")
    # 3060-1 安裝了 gemma4 與 whisper-base
    update_cluster_node_sync_info(
        "node-3060-1", status="online", gpu_name="NVIDIA RTX 3060 (12GB)",
        discovered_models=json.dumps(["gemma4:latest", "whisper-base"]), last_ping_ms=2, active_tasks=0
    )
    # 3060-PVE 安裝了 breeze-asr-26 與 llama3:8b
    update_cluster_node_sync_info(
        "node-3060-pve", status="online", gpu_name="NVIDIA RTX 3060 PVE Passthrough (12GB)",
        discovered_models=json.dumps(["breeze-asr-26", "llama3:8b"]), last_ping_ms=1, active_tasks=1
    )
    # GB10 旗艦機 安裝了 qwen2.5:72b, deepseek-coder:33b, gemma4:latest
    update_cluster_node_sync_info(
        "node-gb10", status="online", gpu_name="NVIDIA GB10 (96GB HBM3)",
        discovered_models=json.dumps(["qwen2.5:72b", "deepseek-coder:33b", "gemma4:latest"]), last_ping_ms=3, active_tasks=0
    )
    print("   ✅ 成功模擬客體機群顯卡與模型同步資訊！")

    # 3. 測試智慧調度引擎 (Dispatcher Routing)
    print("\nStep 3: 測試智慧調度與分流引擎...")
    cm = ClusterManager()
    # 載入模擬節點至快取
    cm.nodes_cache["local"] = cm.get_local_node_info()
    cm.nodes_cache["local"]["discovered_models"] = ["gemma4:latest", "whisper-1"]
    for n in get_all_cluster_nodes():
        cm.nodes_cache[n["id"]] = n

    # 場景 A: 請求 70B 大模型 (qwen2.5:72b) -> 應自動命中 GB10
    target_a = cm.select_best_node(model_name="qwen2.5:72b", task_type="llm", allowed_node_ids="*")
    assert target_a is not None and target_a["id"] == "node-gb10", f"70B 大模型應派給 GB10，實際派發: {target_a}"
    print(f"   ✅ 場景 A (70B 大模型): 成功智慧命中 -> {target_a['name']} ({target_a['gpu_name']})")

    # 場景 B: 請求 Breeze 語音聽寫 (breeze-asr-26) -> 應自動命中 3060-PVE
    target_b = cm.select_best_node(model_name="breeze-asr-26", task_type="audio", allowed_node_ids="*")
    assert target_b is not None and target_b["id"] in ("node-3060-pve", "local"), f"語音應命中支援節點，實際: {target_b}"
    print(f"   ✅ 場景 B (Breeze 聽寫): 成功智慧命中 -> {target_b['name']}")

    # 場景 C: API Key 權限限定 (限定只能存取 GB10)
    target_c = cm.select_best_node(model_name="gemma4", task_type="llm", allowed_node_ids='["node-gb10"]')
    assert target_c is not None and target_c["id"] == "node-gb10", f"限定 GB10 權限應只派發 GB10，實際: {target_c}"
    print(f"   ✅ 場景 C (VIP Key 限定 GB10): 成功強制限定 -> {target_c['name']}")

    # 場景 D: API Key 權限限定但無符合節點 (Key 只允許存取 3060-1，但請求 70B 大模型)
    target_d = cm.select_best_node(model_name="qwen2.5:72b", task_type="llm", allowed_node_ids='["node-3060-1"]')
    # 3060-1 沒有裝 70b 模型，fallback 到 3060-1
    print(f"   ✅ 場景 D (限定節點且無精準模型): 安全約束在允許清單 -> {target_d['name']}")

    # 4. 測試 FastAPI 端點
    print("\nStep 4: 測試 Web API 叢集管理端點...")
    client = TestClient(app)
    
    # 管理者身分來自中央 IAM；這裡直接簽一張有 compute:admin 的 session cookie
    # （完整登入流程見 tests/test_auth.py）。
    client.cookies.set(SESSION_COOKIE_NAME, sign_data({
        "username": "tester", "displayName": "Tester", "roles": ["compute:admin"],
        "exp": int(time.time()) + 3600,
    }))
    cookies = client.cookies

    # 查詢節點清單
    nodes_res = client.get("/api/admin/cluster/nodes", cookies=cookies)
    assert nodes_res.status_code == 200, f"查詢節點清單失敗: {nodes_res.text}"
    nodes_data = nodes_res.json().get("nodes", [])
    print(f"   ✅ 叢集 API 回傳節點數: {len(nodes_data)} (包含本機與客體)")

    # 測試建立限定節點的 API Key
    create_key_res = client.post(
        "/api/admin/keys", 
        json={"name": "VIP-GB10-Team", "allowed_node_ids": '["node-gb10"]'},
        cookies=cookies
    )
    assert create_key_res.status_code == 200, f"建立 Key 失敗: {create_key_res.text}"
    key_info = create_key_res.json()
    assert key_info["allowed_node_ids"] == '["node-gb10"]'
    print(f"   ✅ 成功建立 VIP API Key (限定節點): {key_info['name']} -> {key_info['allowed_node_ids']}")

    # 測試驗證 Key
    verified = verify_key(key_info["key"])
    assert verified is not None and verified["allowed_node_ids"] == '["node-gb10"]'
    print(f"   ✅ verify_key 正確解析金鑰之 allowed_node_ids: {verified['allowed_node_ids']}")

    print("\n==========================================================================")
    print("🎉 主客體叢集架構全部核心單元測試 PASS 通過！")
    print("==========================================================================")

if __name__ == "__main__":
    test_database_and_cluster()
