"""和 RAG 系統的連線（比照會議系統的 rag_mirror_client）：

  推送   把「使用中」的知識條目整份送給 RAG 的管理部知識庫（一個新世代的完整快照；每次都是整份，所以哪次失敗了，
         之後某一次成功的推送一定把它涵蓋，不會漏）。失敗只記下來（knowledge_rag_state.pending），不讓學習或管理者的整理失敗。
  查詢   起草月報時，代表「目前登入的使用者」向 RAG 查詢管理部知識庫：向中央 IAM 換一張核發給 RAG 的短效身分斷言，
         RAG 再依這個人的部門決定查得到什麼（非管理部成員查不到）。任何一步失敗都是「這次不參考知識庫」，不會讓月報失敗。

兩邊各自實作 manifest 雜湊（RAG 是另一個獨立部署的服務），靠 tests 比對 rag-system/backend/hashing.py 保證不會悄悄長歪。
"""

import hashlib
import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime

import httpx

from . import knowledge_store
from .config import config

# 凍結的識別：RAG 裡這個知識庫的 (system, collection_key)。system 是 TODO 在中央 IAM 的 client_id（"todo"），
# RAG 那邊也用同一個名字認得這個呼叫系統（/v1/me/* 要比對使用者 assertion 的 azp）。上線後不能改。
SYSTEM_NAME = "todo"
COLLECTION_KEY = "todo-management"
ORIGIN_REF = "todo-management"
CHUNKING_VERSION = "todo-knowledge-v1"
RAG_AUDIENCE = "rag-system"
INDEX_STATUS = {"pending": "等待處理", "indexing": "還在建索引", "ready": "已建好索引", "failed": "建索引失敗", "superseded": "已被更新的一版取代"}
QUERY_MAX_CHARS = 800  # RAG 的 embedding 模型吃不下太長的查詢（會議系統也是這個上限）

_push_lock = threading.Lock()


@dataclass
class PushResult:
    ok: bool
    generation: int | None
    message: str
    skipped: bool = False  # 內容跟上次成功推送的一模一樣，不需要再送


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def manifest_sha256(documents: list[dict]) -> str:
    """跟 rag-system/backend/hashing.py 的 compute_manifest_sha256() 逐字對應的獨立實作。"""
    lines = []
    for doc in documents:
        metadata_json = json.dumps(doc["metadata"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        lines.append(f"{doc['external_ref']}\0{doc['content_sha256']}\0{metadata_json}\0{doc['chunking_strategy']}\0{doc['chunking_version']}")
    lines.sort()
    return sha256_hex("\n".join(lines))


def _day(value: str | None) -> str:
    return value[:10] if value else ""


def source_label(sources: list) -> str:
    """給 RAG 管理頁看的來源摘要（哪張卡片、哪個附件、哪份月報）。"""
    parts = []
    for item in sources[:4]:
        if item.get("t") == "attachment":
            parts.append(f"附件：{item.get('name', '')}")
        elif item.get("t") == "report":
            parts.append(f"月報 {item.get('month', '')}")
        elif item.get("label"):
            parts.append(f"卡片：{item['label']}")
    return "；".join(parts)[:300]


# 寫法與人員職責的條目在 RAG 裡用固定的開頭：查詢時用「月報寫法」「人員與職責」就查得到，不會被一堆系統狀態擠掉。
CONTENT_LEADS = {"style": "月報寫法｜", "people": "管理部人員與職責｜"}


def build_documents(entries: list[dict]) -> list[dict]:
    """條目 → RAG 的文件。標題前加上「自動學習」或「管理者整理」，管理者一眼看得出哪些是系統學的、哪些是人整理過的。"""
    documents = []
    for entry in entries:
        origin = "自動學習" if entry["managed"] == "auto" else "管理者整理"
        content = f"{CONTENT_LEADS.get(entry['kind'], '')}{entry['title']}\n{entry['body']}".strip()
        documents.append({
            "external_ref": entry["ref"],
            "content": content,
            "content_sha256": sha256_hex(content),
            "metadata": {
                "title": entry["title"], "term": entry["title"], "definition": entry["body"],
                "category": f"{origin}・{entry['kindLabel']}", "status": "active", "confidence": "",
                "source_meeting": source_label(entry["sources"]), "source_date": _day(entry["updatedAt"]),
                "kind": entry["kind"], "subject": entry["subject"], "managed": entry["managed"],
            },
            "chunking_strategy": "none",
            "chunking_version": CHUNKING_VERSION,
        })
    return documents


def _headers() -> dict:
    return {"X-System-Key": config.rag_system_key}


def _error_text(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if response is not None:
        return f"HTTP {response.status_code}：{response.text[:200]}"
    return str(exc)[:300]


def push_now(force: bool = False) -> PushResult:
    """把目前使用中的條目整份推送成一個新世代。沒設定 RAG、內容沒變、或 RAG 連不上都不會丟例外。
    force：內容沒變也重送一個新世代（RAG 那邊的索引失敗、卡住時，管理者在學習頁按「重新推送」用；已算好的向量有快取，很快）。

    世代編號在送出前先記下來；送出失敗這個編號就不再使用，之後成功的推送用下一個編號（每次都是完整快照，跳過的世代內容一定被涵蓋）。
    RAG 回「世代比已收到的還舊」（兩邊的編號對不上，例如 RAG 被還原過）時，向 RAG 問目前收到第幾版、接著它的編號再送一次。"""
    if not config.rag_active:
        return PushResult(False, None, "尚未設定 RAG（TODO_RAG_URL 與 TODO_RAG_SYSTEM_KEY）")
    with _push_lock:
        try:
            entries = knowledge_store.active_entries()
            documents = build_documents(entries)
            manifest = manifest_sha256(documents)
            state = knowledge_store.rag_state()
            if not force and not state["pending"] and state["lastManifest"] == manifest and state["lastGeneration"] > 0:
                return PushResult(True, state["lastGeneration"], "內容沒有變動，不需要重新推送", skipped=True)
            generation = state["lastGeneration"] + 1
            for attempt in range(2):
                knowledge_store.update_rag_state(last_generation=generation, last_push_at=datetime.now().astimezone())
                try:
                    response = httpx.put(
                        f"{config.rag_url}/v1/collections/{COLLECTION_KEY}/snapshots/{generation}",
                        json={"manifest_sha256": manifest, "documents": documents, "origin_ref": ORIGIN_REF, "allow_async": True},
                        headers=_headers(), timeout=config.rag_timeout_seconds,
                    )
                    if response.status_code == 409 and attempt == 0:
                        received = _received_generation()
                        if received is not None and received >= generation:
                            generation = received + 1
                            continue
                    response.raise_for_status()
                except (httpx.HTTPError, ValueError) as exc:
                    message = f"推送到 RAG 失敗：{_error_text(exc)}"
                    knowledge_store.update_rag_state(pending=True, last_error=message)
                    return PushResult(False, None, message)
                knowledge_store.update_rag_state(
                    pending=False, last_manifest_sha256=manifest, last_ok_at=datetime.now().astimezone(), last_error="", last_generation=generation,
                )
                return PushResult(True, generation, f"已推送 {len(documents)} 條到 RAG 管理部知識庫（世代 {generation}）")
            return PushResult(False, None, "推送到 RAG 失敗：世代編號對不上")  # pragma: no cover
        except Exception as exc:  # 資料庫等意外：不讓呼叫端（學習、管理者的整理）跟著失敗
            return PushResult(False, None, f"推送時發生未預期的錯誤：{type(exc).__name__}")


def _received_generation() -> int | None:
    try:
        response = httpx.get(f"{config.rag_url}/v1/collections/{COLLECTION_KEY}/status", headers=_headers(), timeout=config.rag_timeout_seconds)
        response.raise_for_status()
        return int(response.json().get("received_generation") or 0)
    except (httpx.HTTPError, ValueError, TypeError):
        return None


def check_connection() -> dict:
    """學習頁的「測試 RAG 連線」：問一次這個知識庫在 RAG 的狀態（不寫任何資料）。"""
    if not config.rag_active:
        missing = [name for name, value in (("TODO_RAG_URL", config.rag_url), ("TODO_RAG_SYSTEM_KEY", config.rag_system_key)) if not value]
        return {"ok": False, "message": "尚未設定 RAG：" + ("、".join(missing) or "TODO_RAG_ENABLED 已關閉")}
    try:
        response = httpx.get(f"{config.rag_url}/v1/collections/{COLLECTION_KEY}/status", headers=_headers(), timeout=config.rag_timeout_seconds)
    except httpx.HTTPError as exc:
        return {"ok": False, "message": f"連不上 RAG：{_error_text(exc)}"}
    if response.status_code == 401:
        return {"ok": False, "message": "RAG 不認得這把金鑰（TODO_RAG_SYSTEM_KEY 要跟 RAG 那邊的 RAG_TODO_SYSTEM_KEY 一樣）"}
    if response.status_code != 200:
        return {"ok": False, "message": f"RAG 回了錯誤（HTTP {response.status_code}）"}
    body = response.json()
    latest = body.get("latest_generation") or {}
    status = latest.get("status")
    message = "可以連線"
    if status:
        label = INDEX_STATUS.get(status, status)
        message += f"；RAG 收到的最新一版（世代 {latest.get('generation')}）{label}"
        if status == "failed" or (latest.get("error") and status != "ready"):
            message += f"（{str(latest.get('error') or '')[:200]}）"
        if status in ("pending", "indexing"):
            message += "，還沒啟用；等一下再測一次，一直卡住請看 RAG 的 log（常見原因是 embedding 呼叫失敗）"
        elif status == "failed":
            message += "；修好 RAG 的 embedding 之後按「重新推送」"
    return {
        "ok": True, "message": message, "receivedGeneration": body.get("received_generation"), "activeGeneration": body.get("active_generation"),
        "exists": bool(body.get("received_generation")), "latestStatus": status, "indexError": latest.get("error"),
    }


# ── 查詢（代表使用者）────────────────────────────────────────────────────

class RagUnavailable(Exception):
    """這次查不了（沒設定、連不上、身分驗證失敗、知識庫還沒建好或這個人看不到）。訊息可以直接顯示。"""


@dataclass
class KnowledgeMatch:
    ref: str
    title: str
    content: str
    score: float
    kind: str = ""
    managed: str = ""
    metadata: dict = field(default_factory=dict)


def _iam_post(path: str, data: dict) -> dict:
    try:
        response = httpx.post(
            f"{config.iam_internal_url}{path}", data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret, **data}, timeout=5,
        )
    except httpx.HTTPError as exc:
        raise RagUnavailable("無法向中央 IAM 取得使用者身分憑證") from exc
    if response.status_code != 200:
        raise RagUnavailable("中央 IAM 沒有核發使用者身分憑證（登入可能已失效）")
    return response.json()


def user_assertion(user_id: str) -> str:
    if not config.oauth_client_secret:
        raise RagUnavailable("本系統沒有設定中央 IAM 的 client secret，無法代表使用者查詢")
    marker = _iam_post("/api/session-marker", {"user_id": user_id}).get("marker")
    if not marker:
        raise RagUnavailable("找不到使用者目前有效的登入")
    return _iam_post("/api/user-assertion", {"user_id": user_id, "session_marker": marker, "audience": RAG_AUDIENCE})["assertion"]


def _user_headers(assertion: str) -> dict:
    return {**_headers(), "Authorization": f"Bearer {assertion}"}


def find_collection_id(assertion: str) -> str:
    try:
        response = httpx.get(f"{config.rag_url}/v1/me/collections", headers=_user_headers(assertion), timeout=config.rag_timeout_seconds)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise RagUnavailable(f"無法查詢 RAG：{_error_text(exc)}") from exc
    for item in response.json().get("collections", []):
        if item.get("system") == SYSTEM_NAME and item.get("collection_key") == COLLECTION_KEY:
            return item["collection_id"]
    raise RagUnavailable("RAG 裡找不到管理部知識庫，或這個帳號沒有查詢它的權限")


class KnowledgeSession:
    """一次月報（或一批查詢）共用的連線：身分憑證與知識庫編號只換一次。"""

    def __init__(self, user_id: str):
        if not config.rag_active:
            raise RagUnavailable("尚未設定 RAG")
        self.assertion = user_assertion(user_id)
        self.collection_id = find_collection_id(self.assertion)

    def query(self, text: str, top_k: int = 3) -> list[KnowledgeMatch]:
        text = re.sub(r"\s+", " ", text).strip()[:QUERY_MAX_CHARS]
        if not text:
            return []
        try:
            response = httpx.post(
                f"{config.rag_url}/v1/me/query",
                json={"query_text": text, "top_k": top_k, "collection_ids": [self.collection_id], "request_id": f"todo-{uuid.uuid4().hex[:12]}"},
                headers=_user_headers(self.assertion), timeout=config.rag_timeout_seconds,
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RagUnavailable(f"查詢 RAG 失敗：{_error_text(exc)}") from exc
        if body.get("state") == "not_ready":
            raise RagUnavailable("管理部知識庫還沒建好索引")
        if body.get("state") == "no_collections":
            raise RagUnavailable("這個帳號查不到管理部知識庫")
        matches = []
        for item in body.get("matches", []):
            metadata = item.get("metadata") or {}
            matches.append(KnowledgeMatch(
                ref=str(item.get("external_ref", "")), title=str(item.get("title") or metadata.get("title") or ""), content=str(item.get("content", "")),
                score=float(item.get("score", 0)), kind=str(metadata.get("kind", "")), managed=str(metadata.get("managed", "")), metadata=metadata,
            ))
        return matches
