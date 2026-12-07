"""和 RAG 系統的連線：以「提問者本人」的身分查知識庫（企劃書：範圍 ＝ 提問者權限 ∩ 助理被允許的範圍）。

做法比照 todo-system／meeting-system：先向中央 IAM 換一張核發給 RAG 的短效身分斷言，再帶著 X-System-Key（證明呼叫的是
本系統）與 Authorization: Bearer <斷言>（證明提問者是誰）呼叫 RAG 的 POST /v1/me/query。誰看得到什麼由 RAG 決定，
這裡不做任何權限判斷，也不快取任何知識內容。任何一步失敗都變成 RagUnavailable，訊息可以直接顯示給員工。"""

from dataclasses import dataclass, field
from urllib.parse import quote

import httpx

from .config import config

# 只給測試用：把網路換成假的（httpx.MockTransport）。正式環境永遠是 None。
TRANSPORT: httpx.AsyncBaseTransport | None = None

RAG_AUDIENCE = "rag-system"
IAM_TIMEOUT_SECONDS = 5


class RagUnavailable(Exception):
    """這次查不了知識庫（沒設定、連不上、身分驗證失敗）。訊息可以直接顯示。"""


class RagNotFound(RagUnavailable):
    """查看原文時，RAG 說沒有這份文件，或這位員工沒有權限看（兩種情況刻意不分，不洩漏文件是否存在）。"""


@dataclass
class Suggestion:
    id: str
    question: str
    collection_id: str = ""
    external_ref: str = ""
    title: str = ""


@dataclass
class Source:
    n: int
    collection_id: str
    collection_key: str
    system: str
    title: str
    folder_path: list[str]
    heading_path: list[str]
    content: str
    score: float
    indexed_at: str | None = None
    keyword_score: float = 0.0
    match_type: str = "semantic"
    external_ref: str = ""  # 文件在知識庫裡的編號；按鈕可以綁到整個知識庫或單一文件


# 「不要用設定裡的門檻」：校準回放要看每一題「沒有門檻時」的真實分數，所以要能明確傳 None。
USE_CONFIGURED = object()


@dataclass
class RagResult:
    # ok＝有達到門檻的片段；no_answer＝有可查的知識庫但沒有相關內容；not_ready＝知識庫還在建索引；
    # no_collections＝範圍內沒有任何看得到且對助理開放的知識庫。
    state: str
    sources: list[Source] = field(default_factory=list)
    top_score: float | None = None
    top_keyword_score: float | None = None
    collections_searched: int = 0
    query_ms: float | None = None


def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, transport=TRANSPORT)


async def _iam_post(client: httpx.AsyncClient, path: str, data: dict) -> dict:
    try:
        response = await client.post(
            f"{config.iam_internal_url}{path}",
            data={"client_id": config.oauth_client_id, "client_secret": config.oauth_client_secret, **data},
            timeout=IAM_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise RagUnavailable("無法向中央 IAM 取得使用者身分憑證") from exc
    if response.status_code != 200:
        raise RagUnavailable("中央 IAM 沒有核發使用者身分憑證（登入可能已失效，請重新整理頁面再試）")
    return response.json()


async def user_assertion(client: httpx.AsyncClient, user_id: str) -> str:
    marker = (await _iam_post(client, "/api/session-marker", {"user_id": user_id})).get("marker")
    if not marker:
        raise RagUnavailable("找不到使用者目前有效的登入")
    data = await _iam_post(client, "/api/user-assertion", {"user_id": user_id, "session_marker": marker, "audience": RAG_AUDIENCE})
    return data["assertion"]


def _source(n: int, match: dict) -> Source:
    heading_path = [str(part) for part in match.get("heading_path") or []]
    title = match.get("title") or (heading_path[-1] if heading_path else "") or match.get("collection_key") or "（未命名）"
    return Source(
        n=n,
        collection_id=str(match.get("collection_id", "")),
        collection_key=str(match.get("collection_key", "")),
        system=str(match.get("system", "")),
        title=str(title),
        folder_path=[str(part) for part in match.get("folder_path") or []],
        heading_path=heading_path,
        content=str(match.get("content", "")),
        score=float(match.get("score", 0.0)),
        indexed_at=match.get("indexed_at"),
        keyword_score=float(match.get("keyword_score") or 0.0),
        match_type=str(match.get("match_type") or "semantic"),
        external_ref=str(match.get("external_ref") or ""),
    )


async def list_collections(user_id: str) -> list[dict]:
    """這個人（提問者本人的身分）看得到、而且已對「工具間助理」開放的知識庫清單。上線前檢查用：
    清單是空的，代表 RAG 管理頁還沒勾「對系統開放 → assistant」，或這個人本來就沒有任何知識庫的觀看權。
    每筆：{"collection_key", "system", "folder_path"}。"""
    if not config.rag_ready:
        raise RagUnavailable("工具間助理還沒有設定知識庫連線，暫時查不了公司知識庫")
    async with _client(config.rag_timeout_seconds) as client:
        assertion = await user_assertion(client, user_id)
        try:
            response = await client.get(
                f"{config.rag_url}/v1/me/collections",
                headers={"X-System-Key": config.rag_system_key, "Authorization": f"Bearer {assertion}"},
            )
        except httpx.TimeoutException as exc:
            raise RagUnavailable("知識庫回應逾時，暫時查不了") from exc
        except httpx.HTTPError as exc:
            raise RagUnavailable("知識庫暫時連不上") from exc
    if response.status_code == 401:
        raise RagUnavailable("知識庫拒絕了這次查詢（身分驗證失敗，請重新整理頁面再試）")
    if response.status_code != 200:
        raise RagUnavailable("知識庫暫時無法查詢")
    return [
        {
            "collection_key": str(item.get("collection_key", "")), "system": str(item.get("system", "")),
            "folder_path": [str(part) for part in item.get("folder_path") or []],
            # 給管理頁的挑選畫面用（舊版 RAG 沒有這幾欄就是空的）
            "collection_id": str(item.get("collection_id", "")), "origin_ref": str(item.get("origin_ref") or ""),
            "write_mode": str(item.get("write_mode") or ""),
            "document_count": item["document_count"] if isinstance(item.get("document_count"), int) else None,
        }
        for item in (response.json().get("collections") or [])
    ]


async def query(user_id: str, query_text: str, *, min_score=USE_CONFIGURED) -> RagResult:
    """min_score 不給就用設定的門檻；校準回放傳 None＝完全不設門檻。"""
    if not config.rag_ready:
        raise RagUnavailable("工具間助理還沒有設定知識庫連線，暫時查不了公司知識庫")
    body: dict = {
        "query_text": query_text[: config.query_max_chars],
        "top_k": config.rag_top_k,
        "max_context_chars": config.rag_max_context_chars,
        "keyword": True,
    }
    threshold = config.rag_min_score if min_score is USE_CONFIGURED else min_score
    if threshold is not None:
        body["min_score"] = threshold
    async with _client(config.rag_timeout_seconds) as client:
        assertion = await user_assertion(client, user_id)
        try:
            response = await client.post(
                f"{config.rag_url}/v1/me/query", json=body,
                headers={"X-System-Key": config.rag_system_key, "Authorization": f"Bearer {assertion}"},
            )
        except httpx.TimeoutException as exc:
            raise RagUnavailable("知識庫回應逾時，暫時查不了") from exc
        except httpx.HTTPError as exc:
            raise RagUnavailable("知識庫暫時連不上") from exc
    if response.status_code == 401:
        raise RagUnavailable("知識庫拒絕了這次查詢（身分驗證失敗，請重新整理頁面再試）")
    if response.status_code != 200:
        raise RagUnavailable("知識庫暫時無法查詢")
    data = response.json()
    sources = [_source(index, match) for index, match in enumerate(data.get("matches") or [], start=1)]
    return RagResult(
        state=data.get("state", "no_answer"), sources=sources, top_score=data.get("top_score"),
        top_keyword_score=data.get("top_keyword_score"), collections_searched=int(data.get("collections_searched") or 0), query_ms=data.get("query_ms"),
    )


async def _call(method: str, path: str, user_id: str, timeout: float, **kwargs) -> httpx.Response:
    """以提問者本人的身分呼叫 RAG（和 query 同一套：先向中央 IAM 換身分斷言）。連不上、逾時、身分驗證失敗都變成 RagUnavailable。"""
    if not config.rag_ready:
        raise RagUnavailable("工具間助理還沒有設定知識庫連線，暫時查不了公司知識庫")
    async with _client(timeout) as client:
        assertion = await user_assertion(client, user_id)
        try:
            response = await client.request(
                method, f"{config.rag_url}{path}",
                headers={"X-System-Key": config.rag_system_key, "Authorization": f"Bearer {assertion}"}, **kwargs,
            )
        except httpx.TimeoutException as exc:
            raise RagUnavailable("知識庫回應逾時，暫時查不了") from exc
        except httpx.HTTPError as exc:
            raise RagUnavailable("知識庫暫時連不上") from exc
    if response.status_code == 401:
        raise RagUnavailable("知識庫拒絕了這次查詢（身分驗證失敗，請重新整理頁面再試）")
    return response


async def suggestions(
    user_id: str, *, limit: int = 30, query: str | None = None, docs: list[tuple[str, str]] | None = None,
) -> list[Suggestion]:
    """這位員工現在讀得到的建議問題（RAG 每次都重新檢查權限，沒有任何快取）。
    query：員工正在輸入的字，RAG 只比對現成的問題清單；docs：只要這幾份文件（知識庫編號, 文件編號）的。"""
    body: dict = {"limit": limit}
    if query:
        body["q"] = query
    if docs:
        body["docs"] = [{"collection_id": collection_id, "external_ref": ref} for collection_id, ref in docs]
    response = await _call("POST", "/v1/me/suggestions", user_id, config.suggest_timeout_seconds, json=body)
    if response.status_code != 200:
        raise RagUnavailable("知識庫暫時無法提供建議問題")
    return [
        Suggestion(
            id=str(item.get("id", "")), question=str(item.get("question", "")),
            collection_id=str(item.get("collection_id", "")), external_ref=str(item.get("external_ref", "")),
            title=str(item.get("title", "")),
        )
        for item in (response.json().get("suggestions") or [])
        if item.get("id") and item.get("question")
    ]


async def document(user_id: str, collection_id: str, external_ref: str) -> dict:
    """「查看原文」：這位員工看得到的那份文件全文。沒有這份文件或沒有權限都是 RagNotFound。"""
    response = await _call(
        "GET", f"/v1/me/collections/{quote(collection_id, safe='')}/documents/{quote(external_ref, safe='/')}",
        user_id, config.source_timeout_seconds,
    )
    if response.status_code in (403, 404):
        raise RagNotFound("找不到這份文件，或你沒有權限查看")
    if response.status_code != 200:
        raise RagUnavailable("知識庫暫時無法讀取原文")
    data = response.json()
    return {
        "title": str(data.get("title") or ""), "content": str(data.get("content") or ""),
        "collection_key": str(data.get("collection_key") or ""),
    }


async def list_documents(user_id: str, collection_id: str, *, q: str = "", refs: list[str] | None = None, limit: int = 500) -> dict:
    """文件挑選清單（只有編號與標題，沒有內容）：這位使用者看得到的那個知識庫裡的文件。
    q＝標題或編號含這串字；refs＝只要這幾份（把已綁定的編號換成標題）。回 {"documents": [{external_ref, title}], "truncated": bool}。"""
    params: list[tuple[str, str]] = [("limit", str(limit))]
    if q:
        params.append(("q", q))
    params.extend(("ref", ref) for ref in (refs or [])[:50])
    response = await _call("GET", f"/v1/me/collections/{quote(collection_id, safe='')}/documents", user_id, config.suggest_timeout_seconds, params=params)
    if response.status_code in (403, 404):
        raise RagNotFound("找不到這個知識庫，或你沒有權限看它的文件")
    if response.status_code != 200:
        raise RagUnavailable("知識庫暫時無法提供文件清單")
    data = response.json()
    return {
        "documents": [
            {"external_ref": str(item.get("external_ref", "")), "title": str(item.get("title") or item.get("external_ref", ""))}
            for item in (data.get("documents") or []) if item.get("external_ref")
        ],
        "truncated": bool(data.get("truncated")),
    }
