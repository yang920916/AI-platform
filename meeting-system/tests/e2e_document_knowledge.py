"""端對端驗證（由 tests/test_document_knowledge.py 在獨立行程裡執行）：
RAG 遠端查詢開啟時，build_knowledge_context 除了 workspace 自己的知識庫，還會接上
「RAG 內自建、已對會議系統開放、使用者有權限使用」的文件知識庫。

只在最外面的網路邊界（requests）做假：IAM 核發身分憑證、RAG 的知識庫清單與查詢。
build_knowledge_context、iam_assertion_client、rag_shadow_query_client 都是真的程式碼。
最後印出一行 "E2E_REPORT:<json>"，由測試檢查。

必須在獨立行程執行：app 套件匯入時就會讀取資料夾設定並啟動背景執行緒。"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]
WORK = tempfile.mkdtemp(prefix="meeting-docknowledge-")
for name in ("uploads", "outputs", "run_history", "user_state", "knowledge_base", "context_pack"):
    os.makedirs(os.path.join(WORK, name), exist_ok=True)
shutil.copytree(MEETING_DIR / "prompts", os.path.join(WORK, "prompts"))
os.environ.update({
    "UPLOAD_DIR": f"{WORK}/uploads", "OUTPUT_DIR": f"{WORK}/outputs", "RUN_HISTORY_DIR": f"{WORK}/run_history",
    "USER_STATE_DIR": f"{WORK}/user_state", "PROMPT_DIR": f"{WORK}/prompts", "CONTEXT_DIR": f"{WORK}/context_pack",
    "KNOWLEDGE_BASE_DIR": f"{WORK}/knowledge_base", "MEETING_AUDIT_LOG_PATH": f"{WORK}/audit.log",
    "IAM_INTERNAL_URL": "http://iam.test", "NOTIFICATION_API_URL": "http://127.0.0.1:9",
    "RAG_SYSTEM_INTERNAL_URL": "http://rag.test", "RAG_MEETING_SYSTEM_KEY": "test-key",
    "RAG_REMOTE_QUERY_ENABLED": "true", "RAG_DOCUMENT_KNOWLEDGE_ENABLED": "true",
})
os.chdir(WORK)
sys.path.insert(0, str(MEETING_DIR))

import requests  # noqa: E402

import app as meeting  # noqa: E402
from app import knowledge_base as kb_module  # noqa: E402

WORKSPACE_COLLECTION = {"collection_id": "ws-1", "system": "meeting-system", "collection_key": "ws-723c06285ed7"}
STYLE_COLLECTION = {"collection_id": "style-1", "system": "meeting-system", "collection_key": "ws-723c06285ed7-minutes-style"}
DOCUMENT_COLLECTION = {"collection_id": "doc-1", "system": "rag-system", "collection_key": "規章制度"}

WORKSPACE_ANSWER = {"state": "ok", "matches": [
    {"external_ref": "r1", "score": 0.9, "content": "示範詞條說明", "metadata": {"term": "示範詞條"}},
]}
DOCUMENT_ANSWER = {"state": "ok", "matches": [
    {"external_ref": "d1", "chunk_index": 0, "score": 0.8, "content": "請假三天以上需主管核准", "metadata": {"title": "請假辦法"},
     "collection_id": "doc-1", "system": "rag-system", "collection_key": "規章制度", "title": "請假辦法"},
]}

state = {"collections": [], "document_status": 200, "document_answer": DOCUMENT_ANSWER, "calls": []}


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code, self._payload, self.text = status_code, payload, json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Server Error for url")


def fake_post(url, **kwargs):
    state["calls"].append(("POST", url, kwargs.get("json")))
    if url.endswith("/api/user-assertion"):
        return FakeResponse(200, {"assertion": "fake-assertion", "expires_in": 300})
    if url.endswith("/v1/me/query"):
        return FakeResponse(state["document_status"], state["document_answer"])
    if "/v1/me/collections/" in url and url.endswith("/query"):
        return FakeResponse(200, WORKSPACE_ANSWER)
    raise AssertionError(f"沒預期到的 POST：{url}")


def fake_get(url, **kwargs):
    state["calls"].append(("GET", url, None))
    if url.endswith("/v1/me/collections"):
        return FakeResponse(200, {"collections": state["collections"]})
    raise AssertionError(f"沒預期到的 GET：{url}")


requests.post, requests.get = fake_post, fake_get
events = []
kb_module.append_run_event = events.append
stages = []

TRANSCRIPT = "今天討論請假辦法與核准流程，請假三天以上要主管核准。"


def run(actor_collection_id="ws-1", use_knowledge_base=True, session_marker="marker"):
    state["calls"].clear()
    events.clear()
    stages.clear()
    actor = meeting.ActorContext("user-1", "總經理室", [], session_marker, actor_collection_id)
    text = kb_module.build_knowledge_context(
        "示範", TRANSCRIPT, use_knowledge_base, "model", "http://llm.invalid", None,
        lambda stage, started, detail="": stages.append((stage, detail)), None, actor,
    )
    document_posts = [call for call in state["calls"] if call[0] == "POST" and call[1].endswith("/v1/me/query")]
    return {"text": text, "events": list(events), "stages": list(stages), "document_posts": [call[2] for call in document_posts],
            "post_count": sum(1 for call in state["calls"] if call[0] == "POST")}


report = {}

# A. 文件知識庫有開放：只查文件知識庫（不含 workspace、寫作風格），內容接在 workspace 知識庫後面
state["collections"] = [WORKSPACE_COLLECTION, STYLE_COLLECTION, DOCUMENT_COLLECTION]
report["opened"] = run()

# B. 沒有任何文件知識庫開放：完全不查、不留紀錄，行為跟以前一樣
state["collections"] = [WORKSPACE_COLLECTION, STYLE_COLLECTION]
report["not_opened"] = run()

# C. 文件知識庫查詢出錯：workspace 知識庫照用，只在紀錄寫原因
state["collections"] = [WORKSPACE_COLLECTION, DOCUMENT_COLLECTION]
state["document_status"] = 500
report["document_error"] = run()
state["document_status"] = 200

# D. 文件知識庫沒有相關內容
state["document_answer"] = {"state": "no_answer", "matches": []}
report["no_answer"] = run()

# E. 索引還沒完成
state["document_answer"] = {"state": "not_ready", "matches": []}
report["not_ready"] = run()
state["document_answer"] = DOCUMENT_ANSWER

# F. 送件時 workspace 知識庫沒解析到（collection id 是空的）：workspace 部分照舊不套用，文件知識庫獨立判斷
report["workspace_unresolved"] = run(actor_collection_id=None)

# G. 沒有登入識別（session_marker 空）：什麼都不查
report["no_session"] = run(session_marker=None)

# H. 使用者沒有開啟知識庫：不查任何東西
report["knowledge_base_off"] = run(use_knowledge_base=False)

print("E2E_REPORT:" + json.dumps(report, ensure_ascii=False))
