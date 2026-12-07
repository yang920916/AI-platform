import contextlib
import fcntl
import hashlib
import json
import os
import re
import tempfile
import traceback
from collections.abc import Callable

import requests

# 獨立讀自己的一份設定值，不去 import app/config.py 的 KNOWLEDGE_BASE_DIR 或
# app 套件裡任何其他東西——app/knowledge_records.py 要在成功寫入
# structured_knowledge.json 之後呼叫這個檔案，如果這個檔案反過來 import
# app.xxx，會在 app 套件初始化到一半時形成循環匯入，跟 queue_client.py／
# central_audit.py 開頭註解講的是同一個理由。呼叫端已經自己讀好 workspace
# 目前的 active 記錄當參數傳進來，這裡完全不知道、也不需要知道
# structured_knowledge.json 實際上是怎麼被讀出來的。

RAG_MIRROR_ENABLED = os.getenv("RAG_MIRROR_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
RAG_SYSTEM_INTERNAL_URL = os.getenv("RAG_SYSTEM_INTERNAL_URL", "http://127.0.0.1:8005").rstrip("/")
RAG_MEETING_SYSTEM_KEY = os.getenv("RAG_MEETING_SYSTEM_KEY", "").strip()
# rag-system 自己的同步接受逾時（RAG_SYNC_ACCEPT_TIMEOUT_SECONDS）預設 10 秒
# （見 rag-system/backend/config.py），這裡故意抓比它長一點，避免伺服器端
# 才剛要處理完，client 這邊就先放棄、判定成失敗。
RAG_MIRROR_TIMEOUT_SECONDS = int(os.getenv("RAG_MIRROR_TIMEOUT_SECONDS", "15"))
# 跟 app/config.py 的 KNOWLEDGE_BASE_DIR 用同一個環境變數名稱、同一個預設值
# ——這是兩份獨立設定剛好指向同一個磁碟目錄，不是共用同一個 Python 物件。
KNOWLEDGE_BASE_DIR = os.getenv("KNOWLEDGE_BASE_DIR", "knowledge_base")
# 這份 metadata／content 映射規則的版本號。以後如果改變「一筆知識記錄要
# 映射成什麼樣的 content/metadata」這個規則，記得把這個字串換掉——
# manifest_sha256 會因此改變，rag-system 才認得出「這是新規則產生的內容」，
# 不會被舊 manifest_sha256 誤判成內容沒變而略過整批更新。
CHUNKING_VERSION = "meeting-record-v1"


# rag-system 的 collection_key 路徑參數只接受 [A-Za-z0-9_-]（見
# rag-system/backend/routes_snapshots.py 的 COLLECTION_KEY_PATTERN），但這裡
# 的 workspace_name 可能是任意中文字串（例如目前實際在用的預設工作區
# 「示範」）。保留合法字元、其餘字元換成連字號當作可辨識的 slug，再接上
# 原始 workspace_name 的 sha256 前 12 碼當後綴：後綴保證不同 workspace_name
# 一定映射到不同 collection_key（即使 slug 部分相同或都是空字串），slug
# 則讓合法字元較多的 workspace_name 在 rag-system 後台仍然可辨識是哪個
# 工作區。這個映射結果決定了 rag-system 那邊 (system, collection_key) 世代
# 序號綁定哪一個 workspace——上線後不能再改這個演算法，否則既有 workspace
# 在 rag-system 端會變成一個世代從頭開始的全新 collection。
_COLLECTION_KEY_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _collection_key_for_workspace(workspace_name: str) -> str:
    slug = _COLLECTION_KEY_UNSAFE_RE.sub("-", workspace_name).strip("-")
    digest = hashlib.sha256(workspace_name.encode("utf-8")).hexdigest()[:12]
    return f"ws-{slug}-{digest}" if slug else f"ws-{digest}"


def _compute_content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _compute_manifest_sha256(documents: list[dict]) -> str:
    """跟 rag-system/backend/hashing.py 的 compute_manifest_sha256() 逐字對應
    的獨立實作——rag-system 是另一個獨立部署的服務，不共用 Python 環境，
    沒辦法直接 import 對方的程式，只能兩邊各自實作、靠測試
    （tests/run_tests.py 的 test_rag_mirror_push()）保證不會悄悄長歪。"""
    lines = []
    for doc in documents:
        metadata_json = json.dumps(doc["metadata"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        lines.append(
            f"{doc['external_ref']}\0{doc['content_sha256']}\0{metadata_json}\0{doc['chunking_strategy']}\0{doc['chunking_version']}"
        )
    lines.sort()
    canonical = "\n".join(lines)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# 只鏡像審核完成後的正式欄位；reviewer_note／source_chunks／source_evidence
# 這類審核過程內部使用的欄位不外流到 rag-system。
_MIRROR_METADATA_FIELDS = ("category", "term", "definition", "confidence", "status", "source_meeting", "source_date")


def _build_documents(active_records: list[dict]) -> list[dict]:
    documents = []
    for record in active_records or []:
        if not isinstance(record, dict):
            continue
        external_ref = str(record.get("id", "")).strip()
        if not external_ref:
            continue
        content = f"{record.get('term', '') or ''}\n{record.get('definition', '') or ''}".strip()
        documents.append({
            "external_ref": external_ref,
            "content": content,
            "content_sha256": _compute_content_sha256(content),
            "metadata": {field: record.get(field, "") for field in _MIRROR_METADATA_FIELDS},
            "chunking_strategy": "none",
            "chunking_version": CHUNKING_VERSION,
        })
    return documents


def _generation_state_path(workspace_name: str) -> str:
    return os.path.join(KNOWLEDGE_BASE_DIR, "workspaces", workspace_name, "rag_mirror_state.json")


@contextlib.contextmanager
def _generation_lock(workspace_name: str):
    """每個 workspace 各自一把鎖，只保護「讀世代編號→遞增→持久化→組
    payload→送出」這整個背景推送流程，完全獨立於
    knowledge_records._structured_knowledge_lock()。如果共用同一把鎖，
    rag-system 一次緩慢或卡住的回應會擋住所有後續對這個 workspace 的知識
    編輯（編輯路徑也要搶 _structured_knowledge_lock），一路擋到 HTTP 逾時，
    那會是真正的功能退化。這裡的鎖只讓「鏡像背景執行緒彼此之間」照順序
    執行，確保先取到的世代編號一定先送達 rag-system——rag-system 會把
    「世代編號比已經收過的還舊」判定成 409 STALE_GENERATION 拒絕，順序
    送反了會平白製造出原本可以避免的失敗。"""
    lock_path = _generation_state_path(workspace_name) + ".lock"
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    with open(lock_path, "a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _read_generation(workspace_name: str) -> int:
    path = _generation_state_path(workspace_name)
    if not os.path.exists(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            return int(json.load(f).get("generation", 0))
    except Exception:
        return 0


def _write_generation(workspace_name: str, generation: int) -> None:
    """原子寫入，比照 knowledge_records.save_structured_knowledge() 同一套
    tempfile＋os.replace() 做法，確保不會寫到一半就被讀到、也不會留下半寫
    的檔案。"""
    path = _generation_state_path(workspace_name)
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".rag_mirror_state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps({"generation": generation}))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def push_workspace_snapshot(
    workspace_name: str, active_records: list[dict] | Callable[[], list[dict]],
) -> int | None:
    """把 workspace 目前的 active 知識整批推送到 rag-system，當作一個新
    世代的完整快照。呼叫端（knowledge_records.mirror_workspace_to_rag_async／
    mirror_workspace_to_rag_sync）已經決定要不要在背景執行緒裡呼叫這裡，
    這裡本身不開執行緒。若呼叫端傳入讀取函式，取得推送鎖後才讀取正本，
    防止較早讀到的內容晚送到 RAG，覆蓋較新的修改。

    世代編號在送出之前就先持久化：如果送出失敗，這個編號就單純不再使用，
    下一次成功推送會用下一個編號繼續——因為每次推送都是「完整快照」而
    不是差異，跳過的世代其內容一定會被之後某一次成功推送整批涵蓋，不會
    遺失。任何失敗（網路錯誤、逾時、rag-system 回傳非 2xx）都只記錄、不
    往外拋例外，符合這個系統「RAG 失敗不得回滾 JSON」的原則——這個函式
    被呼叫的時間點，structured_knowledge.json 本身早就已經寫入成功了。

    成功回傳這次推送用的 generation 編號，提前返回或送出失敗回傳 None。

    這裡再檢查一次 RAG_MIRROR_ENABLED／RAG_MEETING_SYSTEM_KEY，跟呼叫端
    mirror_workspace_to_rag_async() 的檢查重複，是刻意的：這個函式本身要
    保持「不管被誰、從哪裡呼叫，旗標關閉或金鑰沒設定時都絕對安全」。"""
    if not RAG_MIRROR_ENABLED or not RAG_MEETING_SYSTEM_KEY:
        return None
    workspace_name = (workspace_name or "").strip()
    if not workspace_name:
        return None
    try:
        with _generation_lock(workspace_name):
            records = active_records() if callable(active_records) else active_records
            generation = _read_generation(workspace_name) + 1
            _write_generation(workspace_name, generation)

            collection_key = _collection_key_for_workspace(workspace_name)
            documents = _build_documents(records)
            manifest_sha256 = _compute_manifest_sha256(documents)
            url = f"{RAG_SYSTEM_INTERNAL_URL}/v1/collections/{collection_key}/snapshots/{generation}"
            try:
                response = requests.put(
                    url,
                    json={
                        "manifest_sha256": manifest_sha256,
                        "documents": documents,
                        # rag-system 只存得到 collection_key（workspace_name
                        # 的slug+雜湊，單向、不可逆），反向寫入時需要知道原始
                        # workspace名稱才能呼叫回這裡的內部API——這個欄位就是
                        # 專門給那個用途，跟collection_key的雜湊規則完全獨立、
                        # 不影響已凍結的映射演算法。
                        "origin_ref": workspace_name,
                    },
                    headers={"X-System-Key": RAG_MEETING_SYSTEM_KEY},
                    timeout=RAG_MIRROR_TIMEOUT_SECONDS,
                )
                response.raise_for_status()
                return generation
            except requests.RequestException as exc:
                detail = ""
                error_response = getattr(exc, "response", None)
                if error_response is not None:
                    detail = f"（HTTP {error_response.status_code}：{error_response.text[:200]}）"
                print(
                    f"[rag_mirror_client] 推送 workspace={workspace_name} "
                    f"collection_key={collection_key} generation={generation} 到 rag-system 失敗，略過{detail}：{exc}"
                )
                return None
    except Exception:
        traceback.print_exc()
        return None


# ---------------------------------------------------------------------
# 會議紀錄寫作風格（使用者繳交最終版後學到的通則）
#
# 放在跟知識庫鏡像不同的 collection：知識庫那邊的檢索是用逐字稿內容比相似度，
# 風格通則不是用內容比的東西；獨立成一個只有幾筆文件的 collection，查詢時不論
# 查詢文字是什麼都會整批回來，不會被其他知識擠掉。collection_key 的演算法
# 一樣只會增加後綴，不影響已凍結的知識庫映射。
# ---------------------------------------------------------------------

MINUTES_STYLE_CHUNKING_VERSION = "minutes-style-v1"
MINUTES_STYLE_EXTERNAL_REF = "minutes-style-guide"
MINUTES_STYLE_TITLE = "會議紀錄寫作風格"


def minutes_style_collection_key(workspace_name: str) -> str:
    return f"{_collection_key_for_workspace(workspace_name)}-minutes-style"


def _minutes_style_state_path(workspace_name: str) -> str:
    return os.path.join(KNOWLEDGE_BASE_DIR, "workspaces", workspace_name, "minutes_style_rag_state.json")


def build_minutes_style_documents(rules: list[str], entry_count: int = 0) -> list[dict]:
    rules = [str(rule).strip() for rule in rules or [] if str(rule).strip()]
    if not rules:
        return []
    content = "\n".join(f"- {rule}" for rule in rules)
    return [{
        "external_ref": MINUTES_STYLE_EXTERNAL_REF,
        "content": content,
        "content_sha256": _compute_content_sha256(content),
        "metadata": {
            "term": MINUTES_STYLE_TITLE, "title": MINUTES_STYLE_TITLE, "definition": content,
            "category": "minutes_style", "status": "active", "rules": rules, "entry_count": entry_count,
        },
        "chunking_strategy": "none",
        "chunking_version": MINUTES_STYLE_CHUNKING_VERSION,
    }]


def push_minutes_style_snapshot(workspace_name: str, rules: list[str], entry_count: int = 0) -> int | None:
    """把目前生效的寫作風格通則整批推送成一個新世代（沒有通則就推送空的，等於清掉）。
    跟 push_workspace_snapshot 一樣：失敗只記錄、不往外拋，回傳世代編號或 None。"""
    if not RAG_MIRROR_ENABLED or not RAG_MEETING_SYSTEM_KEY:
        return None
    workspace_name = (workspace_name or "").strip()
    if not workspace_name:
        return None
    state_path = _minutes_style_state_path(workspace_name)
    try:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        with open(state_path + ".lock", "a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    with open(state_path, "r", encoding="utf-8") as handle:
                        generation = int(json.load(handle).get("generation", 0)) + 1
                except Exception:
                    generation = 1
                with open(state_path, "w", encoding="utf-8") as handle:
                    json.dump({"generation": generation}, handle)
                collection_key = minutes_style_collection_key(workspace_name)
                documents = build_minutes_style_documents(rules, entry_count)
                try:
                    response = requests.put(
                        f"{RAG_SYSTEM_INTERNAL_URL}/v1/collections/{collection_key}/snapshots/{generation}",
                        json={
                            "manifest_sha256": _compute_manifest_sha256(documents),
                            "documents": documents,
                            # 故意不是 workspace 名稱：rag-system 管理介面若有人直接編輯這個 collection 的文件，
                            # 反向寫入會轉到不存在的工作區而失敗，不會誤改到知識庫。
                            "origin_ref": f"__minutes_style__:{workspace_name}",
                        },
                        headers={"X-System-Key": RAG_MEETING_SYSTEM_KEY},
                        timeout=RAG_MIRROR_TIMEOUT_SECONDS,
                    )
                    response.raise_for_status()
                    return generation
                except requests.RequestException as exc:
                    print(f"[rag_mirror_client] 推送寫作風格 workspace={workspace_name} generation={generation} 失敗，略過：{exc}")
                    return None
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except Exception:
        traceback.print_exc()
        return None
