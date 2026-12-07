"""端對端驗證（由 tests/test_knowledge_bulk.py 在獨立行程裡執行）：
RAG 管理頁把一個檔案切成數段、一次寫進會議系統的知識庫（POST /internal/knowledge/{workspace}/bulk）。
真正的函式、真正的路由、真正寫到磁碟的 structured_knowledge.json；只有「同步到 RAG」沒開（跟本機開發一樣）。
最後印出一行 "E2E_REPORT:<json>"，由測試檢查。

必須在獨立行程執行：app 套件匯入時就會讀取資料夾設定並啟動背景執行緒。"""
import json
import os
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

MEETING_DIR = Path(__file__).resolve().parents[1]
WORK = tempfile.mkdtemp(prefix="meeting-knowledgebulk-")
for name in ("uploads", "outputs", "run_history", "user_state", "knowledge_base", "context_pack"):
    os.makedirs(os.path.join(WORK, name), exist_ok=True)
shutil.copytree(MEETING_DIR / "prompts", os.path.join(WORK, "prompts"))
os.environ.update({
    "UPLOAD_DIR": f"{WORK}/uploads", "OUTPUT_DIR": f"{WORK}/outputs", "RUN_HISTORY_DIR": f"{WORK}/run_history",
    "USER_STATE_DIR": f"{WORK}/user_state", "PROMPT_DIR": f"{WORK}/prompts", "CONTEXT_DIR": f"{WORK}/context_pack",
    "KNOWLEDGE_BASE_DIR": f"{WORK}/knowledge_base", "MEETING_AUDIT_LOG_PATH": f"{WORK}/audit.log",
    "IAM_INTERNAL_URL": "http://127.0.0.1:9", "NOTIFICATION_API_URL": "http://127.0.0.1:9",
    "MEETING_KNOWLEDGE_WRITE_API_KEY": "write-key",
    # 一個容器都不連：向量補算、同步到 RAG 都指向連不上的位址，失敗只印 traceback、不影響寫入
    "OLLAMA_HOST": "http://127.0.0.1:9", "RAG_MIRROR_ENABLED": "false",
})
os.chdir(WORK)
sys.path.insert(0, str(MEETING_DIR))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
import requests  # noqa: E402

import app as meeting  # noqa: E402
from app import knowledge_records  # noqa: E402
import rag_mirror_client  # noqa: E402
import routes_api  # noqa: E402

WORKSPACE = "示範"


def stored():
    return meeting.load_structured_knowledge(WORKSPACE)


def item(term, definition="說明內容", category="rules", **extra):
    return {"category": category, "term": term, "definition": definition, "confidence": "人工確認", "status": "active",
            "reviewer_note": "由檔案「請假辦法.docx」匯入", **extra}


report = {}

# 直接呼叫函式 ---------------------------------------------------------
created, message = meeting.create_knowledge_records_bulk(WORKSPACE, [
    item("請假辦法 › 第一章 總則", "三天以上需主管核准。"),
    item("請假辦法 › 第二章 病假", "病假需附證明。"),
    item("請假辦法 › 第三章 事假", "事假一年最多十四日。"),
])
records = stored()
report["created"] = {
    "created": created, "message": message, "count": len(records),
    "categories": sorted({r["category"] for r in records}), "ids_unique": len({r["id"] for r in records}) == len(records),
    "notes": sorted({r["reviewer_note"] for r in records}), "statuses": sorted({r["status"] for r in records}),
    "terms": [r["term"] for r in records], "target_files": sorted({r["target_file"] for r in records}),
}

# 一筆不合格，整批都不寫
before = stored()
created, message = meeting.create_knowledge_records_bulk(WORKSPACE, [item("好的段落"), item("沒有內容", definition="  "), item("後面的段落")])
report["atomic_blank_definition"] = {"created": created, "message": message, "unchanged": stored() == before}
created, message = meeting.create_knowledge_records_bulk(WORKSPACE, [item("好的段落"), item("類型怪怪", category="不存在的類型")])
report["atomic_bad_category"] = {"created": created, "message": message, "unchanged": stored() == before}
created, message = meeting.create_knowledge_records_bulk(WORKSPACE, [item("好的段落"), item("  ")])
report["atomic_blank_term"] = {"created": created, "message": message, "unchanged": stored() == before}
created, message = meeting.create_knowledge_records_bulk(WORKSPACE, [item(f"第 {n} 段") for n in range(meeting.BULK_RECORD_LIMIT + 1)])
report["too_many"] = {"created": created, "message": message, "unchanged": stored() == before}
created, message = meeting.create_knowledge_records_bulk(WORKSPACE, [])
report["empty"] = {"created": created, "message": message}

# 同分類同名稱重複放入：更新而不是重複新增
created, message = meeting.create_knowledge_records_bulk(WORKSPACE, [item("請假辦法 › 第一章 總則", "三天以上需主管核准，並於事後補單。")])
records = stored()
first = next(r for r in records if r["term"] == "請假辦法 › 第一章 總則")
report["reupload"] = {"created": created, "count": len(records), "definition": first["definition"]}

# 同一毫秒寫一大批也不會撞號互相覆蓋
many = [item(f"大批段落 {n}", f"內容 {n}") for n in range(120)]
created, message = meeting.create_knowledge_records_bulk(WORKSPACE, many)
records = stored()
report["many"] = {"created": created, "count": len(records), "ids_unique": len({r["id"] for r in records}) == len(records)}

# 內部路由 ------------------------------------------------------------
app = FastAPI()
app.include_router(routes_api.router, prefix="/meeting/api")
client = TestClient(app)
url = f"/meeting/api/internal/knowledge/{WORKSPACE}/bulk"
good = {"acting_admin": "admin1", "records": [item("路由寫入 › 第一段"), item("路由寫入 › 第二段")]}
before_count = len(stored())
report["route"] = {
    "no_key": client.post(url, json=good).status_code,
    "wrong_key": client.post(url, json=good, headers={"X-Internal-Api-Key": "nope"}).status_code,
}
headers = {"X-Internal-Api-Key": "write-key"}
report["route"]["no_actor"] = client.post(url, json={"records": good["records"]}, headers=headers).status_code
report["route"]["records_not_a_list"] = client.post(url, json={"acting_admin": "a", "records": "x"}, headers=headers).status_code
bad = client.post(url, json={"acting_admin": "admin1", "records": [item("好"), item("壞", definition="")]}, headers=headers)
report["route"]["bad_record"] = {"status": bad.status_code, "detail": bad.json().get("detail"), "unchanged": len(stored()) == before_count}
ok = client.post(url, json=good, headers=headers)
report["route"]["ok"] = {"status": ok.status_code, "body": ok.json(), "added": len(stored()) - before_count}
audit = Path(WORK, "audit.log").read_text(encoding="utf-8") if Path(WORK, "audit.log").exists() else ""
report["route"]["audited"] = "rag_proxied_bulk_create" in audit and "admin1" in audit

# 模擬 Ollama 與鏡像請求都還沒回覆，走真正的新增、修改及刪除路由。
slow_workspace = "索引延遲"
slow_url = f"/meeting/api/internal/knowledge/{slow_workspace}"
release = Event()
embedding_started, first_push_started, latest_received = Event(), Event(), Event()
snapshots = []


def slow_embed(text, *args, **kwargs):
    if "索引延遲測試" in text:
        embedding_started.set()
        release.wait(10)
    return [0.1, 0.2]


def slow_push(url, *, json, **kwargs):
    entries = {row["metadata"]["term"]: row["metadata"]["definition"] for row in json["documents"]}
    snapshots.append(entries)
    if len(snapshots) == 1:
        first_push_started.set()
        release.wait(10)
        raise requests.ReadTimeout("模擬第一次同步逾時")
    if entries == {"索引延遲測試": "修改後"}:
        latest_received.set()
    response = requests.Response()
    response.status_code = 200
    return response


knowledge_records.call_ollama_embeddings = slow_embed
rag_mirror_client.requests.put = slow_push
rag_mirror_client.RAG_MEETING_SYSTEM_KEY = "mirror-key"
rag_mirror_client.RAG_MIRROR_ENABLED = True
payload = {**item("索引延遲測試"), "acting_admin": "admin1"}
with ThreadPoolExecutor(max_workers=1) as pool:
    try:
        post = pool.submit(client.post, slow_url, json=payload, headers=headers).result(timeout=4)
        assert embedding_started.wait(4) and first_push_started.wait(4), "背景工作沒有啟動"
        keep = meeting.load_structured_knowledge(slow_workspace)[0]
        imported = pool.submit(
            client.post, f"{slow_url}/bulk",
            json={"acting_admin": "admin1", "records": [item("準備刪除的詞條")]}, headers=headers,
        ).result(timeout=4)
        other = next(r for r in meeting.load_structured_knowledge(slow_workspace) if r["id"] != keep["id"])
        patch = pool.submit(
            client.patch, f"{slow_url}/{keep['id']}", json={**payload, "definition": "修改後"}, headers=headers,
        ).result(timeout=4)
        delete = pool.submit(
            client.request, "DELETE", f"{slow_url}/{other['id']}", json={"acting_admin": "admin1"}, headers=headers,
        ).result(timeout=4)
        responses = (post, imported, patch, delete)
        report["slow_index"] = {
            "status": [r.status_code for r in responses],
            "messages": [r.json().get("message") for r in responses],
            "generation": [r.json().get("generation") for r in responses],
            "source": {r["term"]: r["definition"] for r in meeting.load_structured_knowledge(slow_workspace)},
            "pending_requests": len(snapshots),
        }
    finally:
        release.set()

report["slow_index"]["retried_latest"] = latest_received.wait(7)
report["slow_index"]["snapshots"] = snapshots

print("E2E_REPORT:" + json.dumps(report, ensure_ascii=False))
