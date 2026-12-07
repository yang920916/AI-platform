"""端對端驗證（由 tests/test_backfill_lock.py 在獨立行程裡執行）：
背景補算向量時，呼叫 Ollama（經閘道）的那段時間不能握著知識庫的鎖。

做法：把向量請求換成「卡住直到我放行」的假請求（最外面的網路 requests.post），讓背景補算停在算向量的那一步，
這時主執行緒對同一個 workspace 寫入（update_structured_knowledge），量它要等多久。其餘都是真的程式碼：
backfill_workspace_embeddings_async、update_structured_knowledge、真正寫到磁碟的 structured_knowledge.json。
最後印出一行 "E2E_REPORT:<json>"。

必須在獨立行程執行：app 套件匯入時就會讀取資料夾設定並啟動背景執行緒。"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]
WORK = tempfile.mkdtemp(prefix="meeting-backfilllock-")
for name in ("uploads", "outputs", "run_history", "user_state", "knowledge_base", "context_pack"):
    os.makedirs(os.path.join(WORK, name), exist_ok=True)
shutil.copytree(MEETING_DIR / "prompts", os.path.join(WORK, "prompts"))
os.environ.update({
    "UPLOAD_DIR": f"{WORK}/uploads", "OUTPUT_DIR": f"{WORK}/outputs", "RUN_HISTORY_DIR": f"{WORK}/run_history",
    "USER_STATE_DIR": f"{WORK}/user_state", "PROMPT_DIR": f"{WORK}/prompts", "CONTEXT_DIR": f"{WORK}/context_pack",
    "KNOWLEDGE_BASE_DIR": f"{WORK}/knowledge_base", "MEETING_AUDIT_LOG_PATH": f"{WORK}/audit.log",
    "IAM_INTERNAL_URL": "http://127.0.0.1:9", "NOTIFICATION_API_URL": "http://127.0.0.1:9",
    "RAG_MIRROR_ENABLED": "false",
})
os.chdir(WORK)
sys.path.insert(0, str(MEETING_DIR))

import requests  # noqa: E402

import app as meeting  # noqa: E402
from app import knowledge_records as kr  # noqa: E402

WORKSPACE = "鎖測試"
gate = threading.Event()          # 放行向量請求
started = threading.Event()       # 向量請求已經開始（背景補算停在算向量）
state = {"embed_calls": 0}


class FakeResponse:
    status_code = 200
    headers: dict = {}
    text = ""

    def json(self):
        return {"embedding": [0.1, 0.2, 0.3]}

    def raise_for_status(self):
        return None


def fake_post(url, **kwargs):
    if url.endswith("/api/embeddings"):
        state["embed_calls"] += 1
        started.set()
        gate.wait(30)             # 閘道很慢（或一直 502 重試）時，這一步就是卡住
        return FakeResponse()
    raise AssertionError(f"沒預期到的 POST：{url}")


requests.post = fake_post


def record(record_id, term, definition):
    return {"id": record_id, "workspace": WORKSPACE, "category": "glossary", "term": term, "definition": definition,
            "confidence": "人工確認", "status": "active"}


def stored():
    return {item["id"]: item for item in kr.load_structured_knowledge(WORKSPACE)}


kr.save_structured_knowledge(WORKSPACE, [record("a", "甲", "甲的說明"), record("b", "乙", "乙的說明")])

report = {}
kr.backfill_workspace_embeddings_async(WORKSPACE)
report["embedding_started"] = started.wait(15)

# 背景補算正卡在「算向量」：這時別人要寫入同一個 workspace，不能被它擋住
t0 = time.monotonic()


def edit(fresh_records):
    for item in fresh_records:
        if item["id"] == "a":
            item["definition"] = "甲的說明（算向量的期間被人改過）"
    fresh_records.append(record("c", "丙", "丙是算向量期間新增的"))
    return True


kr.update_structured_knowledge(WORKSPACE, edit)
report["write_waited_seconds"] = round(time.monotonic() - t0, 2)

# 放行向量：背景補算完成，向量寫回
gate.set()
deadline = time.monotonic() + 20
while time.monotonic() < deadline:
    items = stored()
    if items["b"].get("embedding"):
        break
    time.sleep(0.2)
items = stored()
report["b_has_embedding"] = bool(items["b"].get("embedding"))
report["b_hash_matches"] = not kr.embedding_is_stale(items["b"])
report["edited_a_kept_its_new_text"] = items["a"]["definition"] == "甲的說明（算向量的期間被人改過）"
report["edited_a_did_not_get_the_old_vector"] = kr.embedding_is_stale(items["a"])
report["c_kept"] = "c" in items

# 向量一直失敗：已經算好的仍然寫回、整個過程不握鎖
gate.set()
state["embed_calls"] = 0


def failing_post(url, **kwargs):
    state["embed_calls"] += 1
    raise requests.exceptions.ConnectionError("連不上閘道")


requests.post = failing_post
kr.save_structured_knowledge(WORKSPACE, [record("d", "丁", "丁的說明"), record("e", "戊", "戊的說明")])
kr.backfill_workspace_embeddings_async(WORKSPACE)
time.sleep(1.5)
report["failing_gateway"] = {"embed_calls": state["embed_calls"], "records_intact": sorted(stored()) == ["d", "e"]}

print("E2E_REPORT:" + json.dumps(report, ensure_ascii=False), flush=True)
os._exit(0)
