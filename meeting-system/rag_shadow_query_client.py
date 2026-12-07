"""Phase 3 Slice 2：對正式會議流程裡一小部分真實請求，額外（不是取代）
打一次 rag-system 的 /query API，記錄跟 local 檢索是否一致，為之後真的
要把查詢切到 remote（Phase 4 canary）之前先長期累積「兩邊到底多常一致」
的真實資料。

刻意放在 meeting-system 根目錄、不 import app/ 底下任何東西——跟
rag_mirror_client.py 同一個理由（避免循環匯入，見該檔案開頭的說明）：
app/pipeline.py 會 import 這個模組，如果這個模組反過來 import app.xxx，
會在 app 套件初始化到一半時形成循環匯入。環境變數也因此直接讀
os.getenv()，不經過 app/config.py 的 config_bool()。

呼叫端（app/knowledge_base.py::retrieve_relevant_knowledge）必須自己把
maybe_shadow_query() 包在 try/except 裡——這個模組不假設呼叫端會這樣做，
但這裡的每個函式也都設計成不應該在呼叫端的執行緒上拋出例外（背景工作
全部丟進新開的 daemon thread，thread 內部自己 try/except 到底）。"""

import json
import os
import random
import threading
import time
import traceback

import requests

import iam_assertion_client  # 同層級的 sibling import，不經過 app 套件
import rag_mirror_client  # 同層級的 sibling import，不經過 app 套件

RAG_SHADOW_QUERY_ENABLED = os.getenv("RAG_SHADOW_QUERY_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
RAG_SHADOW_QUERY_SAMPLE_PERCENT = max(0, min(100, int(os.getenv("RAG_SHADOW_QUERY_SAMPLE_PERCENT", "5"))))
RAG_SHADOW_QUERY_TIMEOUT_SECONDS = int(os.getenv("RAG_SHADOW_QUERY_TIMEOUT_SECONDS", "5"))
RAG_SHADOW_QUERY_LOG_PATH = os.getenv("RAG_SHADOW_QUERY_LOG_PATH", "rag_shadow_query.log")

# 全域、non-blocking：抓不到鎖就直接放棄這次shadow query（記一筆
# skipped_busy），不排隊、不等待——對應企劃書「concurrency=1、忙碌時可
# 丟棄」的要求。meeting-system本身是單一process（沒有多個uvicorn
# worker），所以這一個鎖就能讓全系統同時最多一個shadow query在跑，不只
# 是單一worker內。
_SHADOW_QUERY_GATE = threading.Lock()


def maybe_shadow_query(workspace_name, query, scored, top_k, local_ms, *, run_id):
    """接在 retrieve_relevant_knowledge() 真正算完 local 檢索結果之後同步
    呼叫。必須維持極輕量：旗標關閉或沒抽中樣時，只做幾個便宜的in-memory
    判斷就return，連thread都不開——這樣絕大多數真實請求在這條路徑上的
    額外開銷趨近於零。"""
    if not RAG_SHADOW_QUERY_ENABLED or not query or not scored:
        return
    if random.randint(1, 100) > RAG_SHADOW_QUERY_SAMPLE_PERCENT:
        return
    local_results = [{"id": record.get("id"), "score": score} for score, record in scored]
    threading.Thread(
        target=_run_shadow_query,
        args=(workspace_name, query, local_results, top_k, local_ms, run_id),
        daemon=True,
    ).start()


def _run_shadow_query(workspace_name, query, local_results, top_k, local_ms, run_id):
    collection_key = rag_mirror_client._collection_key_for_workspace(workspace_name)
    if not _SHADOW_QUERY_GATE.acquire(blocking=False):
        _log_event({
            "run_id": run_id, "workspace": workspace_name, "collection_key": collection_key,
            "top_k": top_k, "state": "skipped_busy",
        })
        return
    try:
        remote = query_remote(
            rag_mirror_client.RAG_SYSTEM_INTERNAL_URL, rag_mirror_client.RAG_MEETING_SYSTEM_KEY,
            collection_key, query, top_k, run_id, timeout=RAG_SHADOW_QUERY_TIMEOUT_SECONDS,
        )
        entry = {
            "run_id": run_id, "workspace": workspace_name, "collection_key": collection_key,
            "top_k": top_k, "local_ms": local_ms,
        }
        if remote.get("state") == "ok":
            remote_results = [{"external_ref": m["external_ref"], "score": m["score"]} for m in remote.get("matches", [])]
            local_ids = {r["id"] for r in local_results}
            remote_ids = {r["external_ref"] for r in remote_results}
            entry.update({
                "state": classify(local_ids, remote_ids),
                "active_generation": remote.get("active_generation"),
                "local_results": local_results,
                "remote_results": remote_results,
                "only_local": sorted(local_ids - remote_ids),
                "only_remote": sorted(remote_ids - local_ids),
                "remote_ms": remote.get("elapsed_ms"),
                "remote_embedding_ms": remote.get("embedding_ms"),
            })
        else:
            entry.update({"state": remote.get("state", "error"), "detail": remote.get("detail", "")})
        _log_event(entry)
    except Exception as exc:
        _log_event({
            "run_id": run_id, "workspace": workspace_name, "collection_key": collection_key,
            "top_k": top_k, "state": "error", "detail": str(exc),
        })
    finally:
        _SHADOW_QUERY_GATE.release()


def query_remote(base_url, system_key, collection_key, query, top_k, request_id, timeout):
    """從 scripts/rag_replay_check.py 原本的 remote_top_k() 抽出來的共用
    邏輯：同一套 /status 新鮮度判斷（latest_generation 追上
    active_generation 才信任它的manifest——兩者世代號不同時，latest的
    manifest不對應目前生效的內容，誤用會把索引落後誤判成演算法差異）、
    同一套 /query request body。timeout沒有預設值：這裡（background
    thread，要求短超時）跟rag_replay_check.py（人工離線工具，可以等久一
    點）的timeout考量不同，故意強制每個呼叫端自己明確決定，不共用一個
    可能兩邊都不合適的預設值。"""
    headers = {"X-System-Key": system_key}

    status_resp = requests.get(f"{base_url}/v1/collections/{collection_key}/status", headers=headers, timeout=timeout)
    status_resp.raise_for_status()
    status = status_resp.json()
    active_generation = status.get("active_generation")
    latest_generation = status.get("latest_generation")

    if active_generation is None or latest_generation is None or latest_generation.get("generation") != active_generation:
        return {"state": "not_settled", "detail": json.dumps(status, ensure_ascii=False)}

    body = {
        "required_generation": active_generation,
        "required_manifest_sha256": latest_generation["manifest_sha256"],
        "query_text": query,
        "top_k": top_k,
        "request_id": request_id,
    }
    started = time.monotonic()
    resp = requests.post(f"{base_url}/v1/collections/{collection_key}/query", json=body, headers=headers, timeout=timeout)
    elapsed_ms = (time.monotonic() - started) * 1000
    if resp.status_code != 200:
        return {"state": "error", "detail": f"HTTP {resp.status_code}: {resp.text[:300]}"}

    payload = resp.json()
    payload["state"] = "ok"
    payload["elapsed_ms"] = elapsed_ms
    return payload


def query_remote_as_user(collection_id, query, assertion, top_k, request_id, timeout):
    """Phase 4 Slice 2：真正代表使用者查詢rag-system（不是shadow query）。
    跟query_remote()不同——這裡打/v1/me/collections/{id}/query，刻意不做
    /status的generation/manifest新鮮度判斷：使用者代理查詢從不追蹤世代，
    rag-system的execute_user_query()本身已經把這個概念拿掉，永遠查目前的
    active_generation；硬套query_remote()既有的freshness-gate邏輯會混淆
    兩種不同語意的呼叫，所以是獨立函式，不是同一函式的參數變體。回傳值
    的"state"欄位（"ok"/"not_ready"）是呼叫端(build_knowledge_context)
    判斷要不要套用知識庫的依據，不需要呼叫端自己接exception handler。"""
    headers = {"X-System-Key": rag_mirror_client.RAG_MEETING_SYSTEM_KEY, "Authorization": f"Bearer {assertion}"}
    body = {"query_text": query, "top_k": top_k, "request_id": request_id}
    resp = requests.post(
        f"{rag_mirror_client.RAG_SYSTEM_INTERNAL_URL}/v1/me/collections/{collection_id}/query",
        json=body, headers=headers, timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def list_my_collections(assertion, timeout):
    headers = {"X-System-Key": rag_mirror_client.RAG_MEETING_SYSTEM_KEY, "Authorization": f"Bearer {assertion}"}
    resp = requests.get(f"{rag_mirror_client.RAG_SYSTEM_INTERNAL_URL}/v1/me/collections", headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json().get("collections", [])


def resolve_collection_id_for_workspace(workspace_name, subject_id, session_marker, timeout=5):
    """§6.3送件時驗證：用一張剛核發的assertion查詢使用者實際被授權看到的
    collection清單，確認這個workspace對應的collection在清單內，回傳
    collection_id；任何失敗（assertion核發失敗、連線失敗、workspace沒有
    對應的collection）都回傳None、不往外拋例外——呼叫端(routes_user.py的
    submit_upload)不應該因為這段檢查失敗就擋下使用者上傳，跟Phase 4
    fail-open-without-KB的決定保持一致（背景工作真正查詢時失敗才不套用
    知識庫，送件這一刻同樣不能用「擋下使用者」的方式失敗關閉）。"""
    try:
        assertion = iam_assertion_client.fetch_user_assertion(subject_id, session_marker)
        collections = list_my_collections(assertion, timeout)
        collection_key = rag_mirror_client._collection_key_for_workspace(workspace_name)
        match = next((c for c in collections if c.get("collection_key") == collection_key), None)
        return match["collection_id"] if match else None
    except Exception:
        traceback.print_exc()
        return None


# ---------------------------------------------------------------------------
# 文件知識庫（RAG 內自建的知識庫）：會議分析時，除了這個 workspace 自己的知識庫，
# 也參考「已開放給會議系統、而且這位使用者有權限使用」的文件知識庫。
#
# 範圍只限 RAG 自己建立的知識庫（system 固定是 "rag-system"）：其他 workspace 的
# 知識庫、寫作風格知識庫雖然也對會議系統開放，但各有自己的用途，不能因為「使用者看得到」
# 就混進這場會議的分析裡。管理者要在 RAG 管理頁對會議系統打開開關，這裡才會查到；
# 沒有任何知識庫開放時，這裡什麼都不做、也不留紀錄。
# ---------------------------------------------------------------------------

NATIVE_DOCUMENT_SYSTEM = "rag-system"
RAG_DOCUMENT_KNOWLEDGE_ENABLED = os.getenv("RAG_DOCUMENT_KNOWLEDGE_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
RAG_DOCUMENT_TOP_K = max(1, int(os.getenv("RAG_DOCUMENT_TOP_K", "5")))
RAG_DOCUMENT_MAX_CONTEXT_CHARS = max(0, int(os.getenv("RAG_DOCUMENT_MAX_CONTEXT_CHARS", "6000")))


def _document_min_score():
    """相關度門檻：沒設就不過濾（取最相關的幾段）。要用真實會議回放校準後才設，不憑感覺猜。"""
    raw = os.getenv("RAG_DOCUMENT_MIN_SCORE", "").strip()
    return float(raw) if raw else None


def query_documents_as_user(collection_ids, query, assertion, top_k, min_score, max_context_chars, timeout):
    """一次查詢多個文件知識庫（POST /v1/me/query）。範圍由呼叫端給定，RAG 端仍會依使用者權限
    與這個子系統的開放設定再過濾一次，範圍裡看不到的知識庫會被靜默略過。"""
    headers = {"X-System-Key": rag_mirror_client.RAG_MEETING_SYSTEM_KEY, "Authorization": f"Bearer {assertion}"}
    body = {"query_text": query, "top_k": top_k, "collection_ids": list(collection_ids), "keyword": True}
    if min_score is not None:
        body["min_score"] = min_score
    if max_context_chars:
        body["max_context_chars"] = max_context_chars
    resp = requests.post(f"{rag_mirror_client.RAG_SYSTEM_INTERNAL_URL}/v1/me/query", json=body, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def render_document_matches(matches):
    """把文件知識庫查到的片段排成一段文字，接在 workspace 知識庫的內容後面。"""
    lines = ["# Reference Documents"]
    for match in matches:
        metadata = match.get("metadata") or {}
        heading = match.get("title") or metadata.get("title") or match.get("external_ref", "未命名")
        source = match.get("collection_key") or ""
        lines.append(f"\n## {heading}" + (f"（{source}）" if source else ""))
        lines.append(f"- score：{match.get('score', 0):.3f}")
        lines.append(f"- content：{match.get('content', '')}")
    return "\n".join(lines).strip() + "\n"


def fetch_document_knowledge(subject_id, session_marker, query, timeout):
    """回傳 {"state", "matches", "sources", "reason"}。state：
      disabled／none  不需要做任何事（功能關閉，或沒有任何文件知識庫開放給這個使用者）；
      ok              查到相關片段（matches、sources 有值）；
      no_answer       有開放的文件知識庫，但沒有相關內容；
      not_ready       文件知識庫索引還沒完成；
      error           任何失敗（身分憑證、連線、RAG 回錯誤）——呼叫端只記錄原因、照常繼續。
    這個函式不會拋出例外：文件知識庫是額外的參考，不能因為它失敗就影響會議處理。"""
    empty = {"matches": [], "sources": [], "reason": ""}
    if not RAG_DOCUMENT_KNOWLEDGE_ENABLED:
        return {**empty, "state": "disabled"}
    if not subject_id or not session_marker or not (query or "").strip():
        return {**empty, "state": "none"}
    try:
        assertion = iam_assertion_client.fetch_user_assertion(subject_id, session_marker)
        collections = list_my_collections(assertion, timeout)
        document_ids = [c["collection_id"] for c in collections if c.get("system") == NATIVE_DOCUMENT_SYSTEM and c.get("collection_id")]
        if not document_ids:
            return {**empty, "state": "none"}
        result = query_documents_as_user(
            document_ids, query, assertion, RAG_DOCUMENT_TOP_K, _document_min_score(), RAG_DOCUMENT_MAX_CONTEXT_CHARS, timeout,
        )
    except Exception as exc:
        traceback.print_exc()
        return {**empty, "state": "error", "reason": f"error:{exc}"}
    state = result.get("state")
    matches = result.get("matches") or []
    if state == "ok" and matches:
        sources = []
        for match in matches:
            name = match.get("collection_key") or ""
            if name and name not in sources:
                sources.append(name)
        return {"state": "ok", "matches": matches, "sources": sources, "reason": ""}
    if state == "no_collections":
        return {**empty, "state": "none"}
    if state in ("no_answer", "not_ready"):
        return {**empty, "state": state}
    return {**empty, "state": "error", "reason": str(state or "unknown")}


def classify(local_ids: set, remote_ids: set) -> str:
    if not local_ids and not remote_ids:
        return "empty"
    if local_ids == remote_ids:
        return "match"
    if local_ids & remote_ids:
        return "partial"
    return "mismatch"


def _log_event(entry: dict) -> None:
    """比照admin_audit_logger.py既有的簡單慣例：純文字、一行一筆JSON，
    不用fcntl.flock——這個codebase把「獨立、不是read-modify-write」的小
    檔案本來就當成可以不用鎖（只有structured_knowledge.json那種真的要
    讀出全部再寫回去的情境才用鎖），這裡比照辦理。"""
    entry.setdefault("timestamp", int(time.time()))
    try:
        with open(RAG_SHADOW_QUERY_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        traceback.print_exc()
