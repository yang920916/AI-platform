"""端對端驗證（由 tests/test_embedding_retry.py 在獨立行程裡執行）：
閘道持續回 502 時，向量（embedding）呼叫只重試幾次、不像會議分析的對話呼叫那樣撐 35 秒。

只把最外面的網路（requests.post）與睡眠（time.sleep）換成假的；call_ollama_embeddings、ensure_record_embedding、
_post_to_ollama 都是真的程式碼。最後印出一行 "E2E_REPORT:<json>"。

必須在獨立行程執行：app 套件匯入時就會讀取資料夾設定並啟動背景執行緒。"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]
WORK = tempfile.mkdtemp(prefix="meeting-embedretry-")
for name in ("uploads", "outputs", "run_history", "user_state", "knowledge_base", "context_pack"):
    os.makedirs(os.path.join(WORK, name), exist_ok=True)
shutil.copytree(MEETING_DIR / "prompts", os.path.join(WORK, "prompts"))
os.environ.update({
    "UPLOAD_DIR": f"{WORK}/uploads", "OUTPUT_DIR": f"{WORK}/outputs", "RUN_HISTORY_DIR": f"{WORK}/run_history",
    "USER_STATE_DIR": f"{WORK}/user_state", "PROMPT_DIR": f"{WORK}/prompts", "CONTEXT_DIR": f"{WORK}/context_pack",
    "KNOWLEDGE_BASE_DIR": f"{WORK}/knowledge_base", "MEETING_AUDIT_LOG_PATH": f"{WORK}/audit.log",
    "IAM_INTERNAL_URL": "http://127.0.0.1:9", "NOTIFICATION_API_URL": "http://127.0.0.1:9",
})
os.chdir(WORK)
sys.path.insert(0, str(MEETING_DIR))

import requests  # noqa: E402

import app as meeting  # noqa: E402
from app import knowledge_records, run_lifecycle  # noqa: E402

state = {"posts": [], "sleeps": [], "status": 502}


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code, self._payload, self.headers, self.text = status_code, payload or {}, {}, ""

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            error = requests.exceptions.HTTPError(f"{self.status_code} Server Error")
            error.response = self
            raise error


def fake_post(url, **kwargs):
    state["posts"].append(url)
    if state["status"] == 200:
        return FakeResponse(200, {"embedding": [0.1, 0.2, 0.3]})
    return FakeResponse(state["status"])


requests.post = fake_post
_real_retry_sleep = run_lifecycle._ollama_502_retry_sleep_seconds


def fake_retry_sleep(attempt):
    # 記下「本來會睡幾秒」，實際不睡。不能把 time.sleep 換掉：app 匯入時啟動的背景執行緒也用它，換掉會變成空轉
    state["sleeps"].append(_real_retry_sleep(attempt))
    return 0


run_lifecycle._ollama_502_retry_sleep_seconds = fake_retry_sleep


def attempt(call):
    state["posts"].clear()
    state["sleeps"].clear()
    try:
        call()
        error = None
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    return {"posts": len(state["posts"]), "sleeps": list(state["sleeps"]), "error": error}


report = {"embedding_attempts_setting": run_lifecycle.OLLAMA_EMBEDDING_502_RETRY_ATTEMPTS, "chat_attempts_setting": run_lifecycle.OLLAMA_502_RETRY_ATTEMPTS}

# 閘道持續 502：向量只試設定的次數
report["embedding_502"] = attempt(lambda: run_lifecycle.call_ollama_embeddings("測試文字", "nomic-embed-text", "http://gateway.test"))

# 對話那套呼叫維持原本的長重試（行為沒變）
report["chat_502"] = attempt(lambda: run_lifecycle._post_to_ollama("http://gateway.test/api/generate", {}, {"model": "m"}, 5))

# 補算一筆知識的向量：失敗就丟例外（呼叫端接得住），而且很快
record = {"term": "請假辦法", "definition": "三天以上需主管核准。"}
report["ensure_record_embedding_502"] = attempt(lambda: knowledge_records.ensure_record_embedding(record, "nomic-embed-text", "http://gateway.test"))
report["record_has_no_embedding_after_failure"] = "embedding" not in record

# 閘道恢復：一次就成功，不睡
state["status"] = 200
report["embedding_ok"] = attempt(lambda: run_lifecycle.call_ollama_embeddings("測試文字", "nomic-embed-text", "http://gateway.test"))

# 不是 502 的錯誤（例如 404 沒有這條路由）：不重試
state["status"] = 404
report["embedding_404"] = attempt(lambda: run_lifecycle.call_ollama_embeddings("測試文字", "nomic-embed-text", "http://gateway.test"))

print("E2E_REPORT:" + json.dumps(report, ensure_ascii=False), flush=True)
os._exit(0)   # app 匯入時啟動的背景執行緒不必等
