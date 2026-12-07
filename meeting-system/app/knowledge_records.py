import contextlib
import fcntl
import gradio as gr
import hashlib
import json
import os
import rag_mirror_client
import re
import tempfile
import threading
import time
import traceback
from datetime import datetime
from typing import Callable
from .candidate_review import CATEGORY_TO_SIMPLE, CATEGORY_TO_TARGET_FILE, KNOWLEDGE_CANDIDATE_CATEGORIES, KNOWLEDGE_TARGET_FILES, SIMPLE_CATEGORY_TO_TARGET_FILE, _apply_candidate_form, candidate_category_help_text, candidate_choices, candidate_definition, candidate_progress_markdown, candidate_table_rows, candidate_title, display_knowledge_category, display_knowledge_status, display_review_status, ensure_candidate_review_fields, find_selector_for_candidate_id, is_accepted_candidate, is_low_confidence, knowledge_field_help_text, normalize_knowledge_candidates, normalize_knowledge_category, normalize_knowledge_status, selected_candidate_index
from .config import DEFAULT_WORKSPACE, KNOWLEDGE_BASE_DIR, OLLAMA_EMBEDDING_MODEL, sanitize_workspace_name
from .run_lifecycle import call_ollama_embeddings, get_runtime_ollama_settings, now_text, read_text, write_text
from .audio_utils import log_debug, normalize_audio_filepath
from .term_matching import normalize_aliases
from .table_render import render_html_table


def record_embedding_text(term: str, definition: str, aliases=None) -> str:
    """算向量與雜湊用的文字。有「常見誤聽（別名）」時一併放進去，讓別名也影響檢索；
    沒有別名時跟加入別名功能之前完全相同，既有詞條不會因此被判定為過期而重算。"""
    text = f"{term or ''}\n{definition or ''}".strip()
    alias_list = normalize_aliases(aliases, term)
    if alias_list:
        text += f"\n常見誤聽：{'、'.join(alias_list)}"
    return text


def content_hash(term: str, definition: str, aliases=None) -> str:
    return hashlib.sha256(record_embedding_text(term, definition, aliases).encode("utf-8")).hexdigest()


def embedding_is_stale(record: dict) -> bool:
    """判斷記錄目前存的向量是否還對應得上目前的 term/definition，不只是
    「有沒有向量」。人工編輯 term/definition 後，舊向量在語意上就是錯的，
    但過去只看「有沒有 embedding」判斷要不要重算，編輯後永遠不會被抓到，
    這裡改成比對 content_hash 是否還跟目前文字一致。沒有 content_hash 欄位
    的舊資料（這次修正之前寫入的）一律視為 stale，強制重算一次，不做欄位
    遷移或「保留舊向量」的特殊路徑。"""
    return not record.get("embedding") or record.get("content_hash") != content_hash(
        record.get("term", ""), record.get("definition", ""), record.get("aliases")
    )


def index_of_record_id(records: list[dict], record_id) -> int | None:
    for index, record in enumerate(records):
        if isinstance(record, dict) and str(record.get("id", "")) == str(record_id):
            return index
    return None


def structured_knowledge_path(workspace_name: str | None) -> str:
    workspace_name = sanitize_workspace_name(workspace_name)
    return os.path.join(KNOWLEDGE_BASE_DIR, "workspaces", workspace_name, "structured_knowledge.json")


def load_structured_knowledge(workspace_name: str | None) -> list[dict]:
    path = structured_knowledge_path(workspace_name)
    if not os.path.exists(path):
        return []
    try:
        data = json.loads(read_text(path))
        return data if isinstance(data, list) else []
    except Exception:
        traceback.print_exc()
        return []


def save_structured_knowledge(workspace_name: str | None, records: list[dict]) -> str:
    """原子寫入：寫進同目錄的臨時檔、fsync、再 os.replace() 取代正式檔，
    避免寫到一半就被讀到。跟 update_structured_knowledge() 的鎖是兩件獨立
    的事——這裡只保證單次寫入本身不會寫壞檔案，不保證多個寫入者之間的
    先後順序或不遺失彼此的修改，那是鎖負責的部分。"""
    path = structured_knowledge_path(workspace_name)
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    payload = json.dumps(records, ensure_ascii=False, indent=2)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".structured_knowledge.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp_path, 0o644)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
    return path


def _structured_knowledge_lock_path(workspace_name: str | None) -> str:
    return structured_knowledge_path(workspace_name) + ".lock"


@contextlib.contextmanager
def _structured_knowledge_lock(workspace_name: str | None):
    """每個 workspace 各自一把鎖，鎖住整個「讀最新內容→修改→寫回」的過程，
    避免背景補向量、審核、手動編輯等不同來源同時操作同一份 JSON 時互相蓋掉
    對方的修改。用 fcntl.flock 而不是 threading.Lock，除了保護同一行程內的
    多個執行緒，未來如果改成多個 process/worker 一樣有效；持有者行程意外
    死掉時 OS 會自動釋放鎖，不會造成死鎖，因此不設 timeout。"""
    lock_path = _structured_knowledge_lock_path(workspace_name)
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    with open(lock_path, "a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def update_structured_knowledge(
    workspace_name: str | None,
    mutate: Callable[[list[dict]], bool | None],
) -> list[dict]:
    """在鎖保護下，重新從磁碟讀取這個 workspace 目前最新的知識，交給
    mutate() 就地修改，除非 mutate() 明確回傳 False（代表沒有東西需要
    存檔，例如要改的記錄已經被別人刪掉了），才會寫回檔案；一律回傳修改
    後的最新記錄清單，讓呼叫端拿去重算 .md 鏡像檔或回傳給前端。"""
    workspace_name = (workspace_name or DEFAULT_WORKSPACE).strip() or DEFAULT_WORKSPACE
    with _structured_knowledge_lock(workspace_name):
        fresh_records = load_structured_knowledge(workspace_name)
        should_save = mutate(fresh_records)
        if should_save is not False:
            save_structured_knowledge(workspace_name, fresh_records)
        return fresh_records


def ensure_record_embedding(
    record: dict,
    model: str,
    host: str,
    api_key: str | None = None,
) -> bool:
    """記錄的向量跟目前 term/definition 對不上（含從未算過、或編輯後失效）
    才呼叫 Ollama 補算一次，回傳是否有更新（供呼叫端判斷要不要存檔）。"""
    if not embedding_is_stale(record):
        return False
    text = record_embedding_text(record.get("term", ""), record.get("definition", ""), record.get("aliases"))
    if not text:
        return False
    embedding = call_ollama_embeddings(text, model, host, api_key)
    if not embedding:
        return False
    record["embedding"] = embedding
    record["content_hash"] = content_hash(record.get("term", ""), record.get("definition", ""), record.get("aliases"))
    return True


def knowledge_record_from_candidate(
    workspace_name: str,
    category: str,
    item: dict,
    source_meeting: str,
    source_date: str,
) -> dict:
    created_at = now_text()
    term = candidate_title(category, item)
    definition = candidate_definition(category, item)
    simple_category = CATEGORY_TO_SIMPLE.get(category, category)
    record_id = str(item.get("knowledge_record_id", "")).strip()
    if not record_id:
        record_id = (
            f"{simple_category}-{int(time.time() * 1000)}-"
            f"{abs(hash(term)) % 100000}"
        )
    return {
        "id": record_id,
        "workspace": workspace_name,
        "category": simple_category,
        "term": term,
        "definition": definition,
        "confidence": item.get("confidence", "人工確認"),
        "status": "noise" if category == "noise_terms" else "active",
        "target_file": item.get(
            "target_file",
            CATEGORY_TO_TARGET_FILE.get(category, "meeting_memory.md"),
        ),
        "source_meeting": source_meeting,
        "source_date": source_date or datetime.now().strftime("%Y-%m-%d"),
        "source_chunks": item.get("source_chunks", []),
        "source_evidence": item.get("source_evidence", []),
        "reviewer_note": item.get("reviewer_note", ""),
        "created_at": created_at,
        "updated_at": created_at,
    }


def upsert_knowledge_record(records: list[dict], new_record: dict) -> tuple[str, str]:
    """依 record id 或「類型＋名稱」更新既有知識，避免重複寫入。"""
    new_id = str(new_record.get("id", "")).strip()
    new_category = str(new_record.get("category", "")).strip()
    new_term = str(new_record.get("term", "")).strip().casefold()

    for index, record in enumerate(records):
        if not isinstance(record, dict):
            continue

        same_id = new_id and str(record.get("id", "")).strip() == new_id
        same_identity = (
            str(record.get("category", "")).strip() == new_category
            and str(record.get("term", "")).strip().casefold() == new_term
        )
        if not (same_id or same_identity):
            continue

        preserved_id = str(record.get("id", "")).strip() or new_id
        preserved_created_at = record.get("created_at", new_record.get("created_at"))
        merged = dict(record)
        merged.update(new_record)
        merged["id"] = preserved_id
        merged["created_at"] = preserved_created_at
        merged["updated_at"] = now_text()
        records[index] = merged
        return preserved_id, "updated"

    records.append(new_record)
    return str(new_record.get("id", "")), "created"


def render_structured_knowledge_markdown(records: list[dict], include_noise: bool = True) -> str:
    lines = ["# Reviewed Knowledge"]
    if not records:
        return "# Reviewed Knowledge\n\n（尚無結構化知識。）\n"
    for record in records:
        if record.get("status") == "rejected":
            continue
        if record.get("status") == "noise" and not include_noise:
            continue
        lines.append(f"\n## {record.get('term', '未命名')}")
        lines.append(f"- id：{record.get('id', '')}")
        lines.append(f"- category：{record.get('category', '')}")
        lines.append(f"- definition：{record.get('definition', '')}")
        record_aliases = normalize_aliases(record.get("aliases"), record.get("term", ""))
        if record_aliases:
            lines.append(f"- 常見誤聽（出現時請視為「{record.get('term', '')}」）：{'、'.join(record_aliases)}")
        lines.append(f"- confidence：{record.get('confidence', '')}")
        lines.append(f"- status：{record.get('status', '')}")
        lines.append(f"- source_meeting：{record.get('source_meeting', '')}")
        lines.append(f"- source_date：{record.get('source_date', '')}")
        lines.append(f"- source_chunks：{', '.join(map(str, record.get('source_chunks', []))) or '未提供'}")
        lines.append(f"- source_evidence：{' / '.join(map(str, record.get('source_evidence', []))) or '未提供'}")
        lines.append(f"- reviewer_note：{record.get('reviewer_note', '')}")
        lines.append(f"- updated_at：{record.get('updated_at', '')}")
    return "\n".join(lines).strip() + "\n"


def refresh_workspace_embeddings(
    workspace_name: str, model: str, host: str, api_key: str | None, *, keep_partial_on_error: bool = False,
) -> list[dict]:
    """取得當次檢索用的快照。向量在鎖外計算，寫回時確認正本文字仍相同。"""
    records = load_structured_knowledge(workspace_name)
    computed: dict[str, dict] = {}
    try:
        for record in records:
            if (isinstance(record, dict) and record.get("status") == "active"
                    and ensure_record_embedding(record, model, host, api_key)):
                computed[str(record.get("id", ""))] = record
    except Exception:
        if not keep_partial_on_error:
            raise
        traceback.print_exc()
    if not computed:
        return records

    def mutate(fresh_records: list[dict]) -> bool:
        updated = 0
        for record in fresh_records:
            probe = computed.get(str(record.get("id", ""))) if isinstance(record, dict) else None
            if probe is None or record.get("status") != "active" or not embedding_is_stale(record):
                continue
            if content_hash(record.get("term", ""), record.get("definition", ""), record.get("aliases")) != probe.get("content_hash"):
                continue
            record["embedding"] = probe["embedding"]
            record["content_hash"] = probe["content_hash"]
            updated += 1
        if updated:
            log_debug(f"補算向量完成：workspace={workspace_name}，補算 {updated} 筆知識。")
        return updated > 0

    update_structured_knowledge(workspace_name, mutate)
    return records


def backfill_workspace_embeddings_async(workspace_name: str) -> None:
    """存檔後在背景補算 active 知識的向量。"""
    def _run():
        try:
            host, _, api_key = get_runtime_ollama_settings()
            refresh_workspace_embeddings(
                workspace_name, OLLAMA_EMBEDDING_MODEL, host, api_key, keep_partial_on_error=True,
            )
        except Exception:
            traceback.print_exc()

    threading.Thread(target=_run, daemon=True).start()


_mirror_workers_lock = threading.Lock()
# 工作區存在於字典就有執行緒在處理，值為 True 代表這期間又有人存檔。
_mirror_workers: dict[str, bool] = {}


def mirror_workspace_to_rag_sync(workspace_name: str) -> int | None:
    """推送最新正本。供背景工作及需要等到推送結束的維運工具使用。"""
    def read_active_records():
        return [
            record for record in load_structured_knowledge(workspace_name)
            if isinstance(record, dict) and record.get("status") == "active"
        ]

    return rag_mirror_client.push_workspace_snapshot(workspace_name, read_active_records)


def mirror_workspace_to_rag_async(workspace_name: str) -> None:
    """同一個工作區由一個背景執行緒推送完整快照。連續存檔會合併後續推送。"""
    if not (rag_mirror_client.RAG_MIRROR_ENABLED and rag_mirror_client.RAG_MEETING_SYSTEM_KEY):
        return
    with _mirror_workers_lock:
        if workspace_name in _mirror_workers:
            _mirror_workers[workspace_name] = True
            return
        _mirror_workers[workspace_name] = False

    def run():
        while True:
            # 逾時後重讀正本再試，讓短暫網路錯誤能自行恢復。
            for delay in (0, 2, 5):
                if delay:
                    time.sleep(delay)
                if mirror_workspace_to_rag_sync(workspace_name) is not None:
                    break
            with _mirror_workers_lock:
                if not _mirror_workers[workspace_name]:
                    del _mirror_workers[workspace_name]
                    return
                _mirror_workers[workspace_name] = False

    threading.Thread(target=run, daemon=True).start()


def sync_structured_knowledge_outputs(workspace_name: str | None) -> str:
    """讀取正本並更新 Markdown，避免較早的請求晚寫而蓋掉新版輸出。"""
    workspace_name = sanitize_workspace_name(workspace_name)
    workspace_dir = os.path.join(KNOWLEDGE_BASE_DIR, "workspaces", workspace_name)
    os.makedirs(workspace_dir, exist_ok=True)
    reviewed_path = os.path.join(workspace_dir, "reviewed_knowledge.md")
    with _structured_knowledge_lock(workspace_name):
        records = load_structured_knowledge(workspace_name)
        write_text(reviewed_path, render_structured_knowledge_markdown(records, include_noise=True))
        for target_file in KNOWLEDGE_TARGET_FILES:
            target_records = [
                record for record in records
                if record.get("target_file") == target_file and record.get("status") in ["active", "inactive", "noise"]
            ]
            if target_file != "meeting_memory.md":
                target_records = [record for record in target_records if record.get("status") != "noise"]
            write_text(os.path.join(workspace_dir, target_file), render_structured_knowledge_markdown(target_records, include_noise=target_file == "meeting_memory.md"))
    backfill_workspace_embeddings_async(workspace_name)
    mirror_workspace_to_rag_async(workspace_name)
    return reviewed_path


def append_reviewed_knowledge(
    candidates_json: str,
    workspace_name: str,
    source_meeting: str,
) -> tuple[str, str | None]:
    try:
        candidate_obj = ensure_candidate_review_fields(json.loads(candidates_json))
    except Exception as e:
        traceback.print_exc()
        return (
            f"❌ knowledge_candidates JSON 格式錯誤：{type(e).__name__}: {str(e)}",
            None,
        )

    workspace_name = (workspace_name or DEFAULT_WORKSPACE).strip() or DEFAULT_WORKSPACE
    source_meeting = source_meeting or "未命名會議"
    source_date_match = re.search(r"\((\d{4}-\d{2}-\d{2})\)", source_meeting)
    source_date = (
        source_date_match.group(1)
        if source_date_match
        else datetime.now().strftime("%Y-%m-%d")
    )
    # 先把每個符合條件的候選項目各自組好 record、算好向量（每筆彼此獨立，
    # 也跟目前檔案內容無關），全部準備好之後才一次進鎖寫入；鎖內只剩單純
    # 的 upsert 迴圈，不包含任何 Ollama 呼叫，把鎖持有時間降到最低。
    prepared: list[tuple[dict, dict]] = []
    accepted_count = 0
    noise_count = 0

    for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
        for item in candidate_obj.get(category, []):
            if not isinstance(item, dict):
                continue
            if item.get("written_to_knowledge") is True:
                continue

            should_write_noise = (
                category == "noise_terms"
                and item.get("review_status") == "noise"
            )
            should_write_formal = (
                category != "noise_terms"
                and is_accepted_candidate(item)
                and item.get("review_status") in ["accepted", "modified"]
                and not is_low_confidence(item.get("confidence"))
            )
            if not (should_write_noise or should_write_formal):
                continue

            record = knowledge_record_from_candidate(
                workspace_name,
                category,
                item,
                source_meeting,
                source_date,
            )
            if not should_write_noise:
                try:
                    embed_host, _, embed_api_key = get_runtime_ollama_settings()
                    ensure_record_embedding(record, OLLAMA_EMBEDDING_MODEL, embed_host, embed_api_key)
                except Exception:
                    # 向量化失敗不影響知識寫入本身；之後檢索時會再嘗試補算一次。
                    traceback.print_exc()
            prepared.append((item, record))
            if should_write_noise:
                noise_count += 1
            else:
                accepted_count += 1

    total_written = accepted_count + noise_count
    if total_written == 0:
        return (
            "目前沒有已確認且尚未寫入的項目。"
            "可逐筆按「儲存並讓系統學習本筆」，或先將項目標記為接受。",
            None,
        )

    updated_count = 0

    def mutate(fresh_records: list[dict]) -> bool:
        nonlocal updated_count
        for item, record in prepared:
            record_id, action = upsert_knowledge_record(fresh_records, record)
            item["knowledge_record_id"] = record_id
            item["written_to_knowledge"] = True
            item["written_at"] = now_text()
            if action == "updated":
                updated_count += 1
        return True

    update_structured_knowledge(workspace_name, mutate)
    reviewed_path = sync_structured_knowledge_outputs(workspace_name)
    message = (
        f"✅ 已寫入 {accepted_count} 筆正式知識，"
        f"並記錄 {noise_count} 筆辨識雜訊。"
    )
    if updated_count:
        message += f"其中 {updated_count} 筆為更新既有知識。"
    message += f"輸出：{reviewed_path}"
    return message, reviewed_path


def build_source_meeting_label(
    title: str,
    date: str,
    audio_file,
) -> str:
    audio_path = normalize_audio_filepath(audio_file)
    source_name = title or (
        os.path.basename(audio_path) if audio_path else "未命名會議"
    )
    return f"{source_name} ({date})" if date else source_name


_DOWNLOAD_FILENAME_UNSAFE_RE = re.compile(r'[\\/:*?"<>|\r\n\t]')


def download_filename_basis(payload: dict) -> str:
    """下載成果檔案的檔名要用什麼當基準：優先用使用者填的會議名稱，沒填
    的話退回原始上傳音檔的檔名（去掉副檔名）——這樣同一場會議下載出來的
    好幾個檔案（逐字稿、會議紀錄、Word 版…）檔名都認得出來是同一批，
    不會永遠都叫 transcript.txt 這種跟哪一場會議都對不起來的通用名稱。"""
    payload = payload or {}
    basis = str(payload.get("meeting_title") or "").strip()
    if not basis:
        audio_file = str(payload.get("audio_file") or "").strip()
        basis = os.path.splitext(audio_file)[0] if audio_file else ""
    basis = _DOWNLOAD_FILENAME_UNSAFE_RE.sub("_", basis)
    basis = re.sub(r"\s+", "_", basis).strip("._")
    return basis[:60] if basis else "meeting"


# 下載檔案的標籤（放在「日期_會議名稱」後面，讓同一場會議下載的多個檔案認得出差別）。
# 會議紀錄的 Word 檔是主要成果，不加標籤；其餘各加一個中文標籤。
DOWNLOAD_FILE_LABELS = {
    "transcript.txt": "原始逐字稿",
    "cleaned_transcript.txt": "逐字稿",
    "topic_clusters.md": "議題分析",
    "meeting_minutes.md": "會議紀錄",
    "chunk_summaries.md": "分段摘要",
}
_MEETING_DATE_PATTERN = re.compile(r"(?<!\d)(\d{4})\D?(\d{1,2})\D?(\d{1,2})(?!\d)")


def _parse_date_text(text) -> str:
    match = _MEETING_DATE_PATTERN.search(str(text or ""))
    if not match:
        return ""
    try:
        return datetime(int(match.group(1)), int(match.group(2)), int(match.group(3))).strftime("%Y%m%d")
    except ValueError:
        return ""


def meeting_date_stamp(payload: dict) -> str:
    """下載檔名開頭的日期（YYYYMMDD）：用使用者填的會議日期（2026/10/07、2026-10-07、
    20261007、2026年10月7日 都可以）；沒填或看不懂時，退回這場會議開始分析的那一天；
    兩者都沒有就回空字串（檔名不加日期）。"""
    payload = payload or {}
    return _parse_date_text(payload.get("meeting_date")) or _parse_date_text(payload.get("started_at"))


def download_filename(payload: dict, extension: str, label: str = "") -> str:
    """下載成果的檔名：「會議日期_會議名稱[_標籤].副檔名」，例如 20261007_季末會議.docx。"""
    parts = [part for part in (meeting_date_stamp(payload), download_filename_basis(payload), label) if part]
    return "_".join(parts) + extension


def learn_candidate_from_form(
    candidate_obj: dict,
    selector: str,
    selected_category: str,
    title: str,
    definition: str,
    confidence: str,
    target_file: str,
    reviewer_note: str,
    workspace_name: str,
    meeting_title: str,
    meeting_date: str,
    audio_file,
):
    (
        candidate_obj,
        new_selector,
        category,
        item,
        changed,
    ) = _apply_candidate_form(
        candidate_obj,
        selector,
        selected_category,
        title,
        definition,
        confidence,
        target_file,
        reviewer_note,
    )

    if not category or not item:
        return (
            candidate_obj,
            json.dumps(candidate_obj or {}, ensure_ascii=False, indent=2),
            candidate_table_rows(candidate_obj or {}),
            gr.update(),
            candidate_progress_markdown(candidate_obj or {}),
            "❌ 找不到選取的候選項目。",
            None,
            False,
            "待審核",
            "待確認",
            "meeting_memory.md",
            candidate_category_help_text("glossary_candidates"),
        )

    cleaned_title = candidate_title(category, item).strip()
    cleaned_definition = candidate_definition(category, item).strip()
    if not cleaned_title:
        return (
            candidate_obj,
            json.dumps(candidate_obj, ensure_ascii=False, indent=2),
            candidate_table_rows(candidate_obj),
            gr.update(choices=candidate_choices(candidate_obj), value=new_selector),
            candidate_progress_markdown(candidate_obj),
            "❌ 請先填寫正確的「名稱／詞條」。",
            None,
            False,
            display_review_status(item.get("review_status", "pending")),
            item.get("confidence", "待確認"),
            item.get("target_file", "meeting_memory.md"),
            candidate_category_help_text(category),
        )

    if category != "noise_terms" and not cleaned_definition:
        return (
            candidate_obj,
            json.dumps(candidate_obj, ensure_ascii=False, indent=2),
            candidate_table_rows(candidate_obj),
            gr.update(choices=candidate_choices(candidate_obj), value=new_selector),
            candidate_progress_markdown(candidate_obj),
            "❌ 請補充這個詞的正確說明，讓後續會議能正確使用。",
            None,
            False,
            display_review_status(item.get("review_status", "pending")),
            item.get("confidence", "待確認"),
            item.get("target_file", "meeting_memory.md"),
            candidate_category_help_text(category),
        )

    # 使用者按下此按鈕即代表人工確認，避免 AI 的低信心阻擋人工修正後的知識。
    item["confidence"] = "人工確認"
    if category == "noise_terms":
        item["accepted"] = False
        item["review_status"] = "noise"
        item["target_file"] = "meeting_memory.md"
    else:
        item["accepted"] = True
        item["review_status"] = "modified" if changed else "accepted"
        item["target_file"] = item.get(
            "target_file",
            CATEGORY_TO_TARGET_FILE.get(category, "meeting_memory.md"),
        )

    workspace_name = (workspace_name or DEFAULT_WORKSPACE).strip() or DEFAULT_WORKSPACE
    source_meeting = build_source_meeting_label(
        meeting_title,
        meeting_date,
        audio_file,
    )
    source_date_match = re.search(r"\((\d{4}-\d{2}-\d{2})\)", source_meeting)
    source_date = (
        source_date_match.group(1)
        if source_date_match
        else datetime.now().strftime("%Y-%m-%d")
    )

    record = knowledge_record_from_candidate(
        workspace_name,
        category,
        item,
        source_meeting,
        source_date,
    )
    # 在這裡（審核當下、使用者主動確認的這一刻）就把向量算好存進去，而不是
    # 留給下一次會議分析臨時補算——retrieve_relevant_knowledge() 每次分析都會
    # 檢查所有 active 知識是否需要重算向量，沒有的話會依序（不是平行）呼叫
    # Ollama 補算，如果累積了一批還沒算過向量的詞條，那個迴圈就會卡在每次
    # 分析的關鍵路徑上，讓使用者明顯感覺變慢。noise_terms 從來不會被拿去檢索
    # （retrieve_relevant_knowledge 只挑 status=="active" 的），算了也是白算，
    # 所以跳過。向量化失敗不影響知識本身寫入——之後真的被檢索到時還是會
    # 自動補算一次，這裡只是盡量把這筆成本挪到審核當下、不要卡到別人的分析。
    if category != "noise_terms":
        try:
            embed_host, _, embed_api_key = get_runtime_ollama_settings()
            ensure_record_embedding(record, OLLAMA_EMBEDDING_MODEL, embed_host, embed_api_key)
        except Exception:
            traceback.print_exc()

    outcome: dict = {}

    def mutate(fresh_records: list[dict]) -> bool:
        record_id, action = upsert_knowledge_record(fresh_records, record)
        outcome["record_id"] = record_id
        outcome["action"] = action
        return True

    update_structured_knowledge(workspace_name, mutate)
    reviewed_path = sync_structured_knowledge_outputs(workspace_name)
    record_id = outcome["record_id"]

    item["knowledge_record_id"] = record_id
    item["written_to_knowledge"] = True
    item["written_at"] = now_text()
    new_selector = find_selector_for_candidate_id(
        candidate_obj,
        item.get("candidate_id", ""),
    )

    action_text = "更新既有知識" if outcome["action"] == "updated" else "新增知識"
    destination = item.get("target_file", "meeting_memory.md")
    message = (
        f"✅ 已{action_text}：「{cleaned_title}」→ {destination}。"
        "後續會議啟用 knowledge_base 時，系統會使用這筆人工確認內容。"
    )

    return (
        candidate_obj,
        json.dumps(candidate_obj, ensure_ascii=False, indent=2),
        candidate_table_rows(candidate_obj),
        gr.update(choices=candidate_choices(candidate_obj), value=new_selector),
        candidate_progress_markdown(candidate_obj),
        message,
        reviewed_path,
        bool(item.get("accepted", False)),
        display_review_status(item.get("review_status", "pending")),
        item.get("confidence", "人工確認"),
        item.get("target_file", "meeting_memory.md"),
        candidate_category_help_text(category),
    )


def write_all_confirmed_candidates_ui(
    candidate_obj: dict,
    workspace_name: str,
    meeting_title: str,
    meeting_date: str,
    audio_file,
):
    candidate_obj = ensure_candidate_review_fields(candidate_obj or {})
    source_meeting = build_source_meeting_label(
        meeting_title,
        meeting_date,
        audio_file,
    )
    message, reviewed_path = append_reviewed_knowledge(
        json.dumps(candidate_obj, ensure_ascii=False),
        workspace_name,
        source_meeting,
    )

    # append_reviewed_knowledge 會在其解析副本中標記 written；此處依已確認狀態同步 UI 標記。
    if reviewed_path:
        for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
            for item in candidate_obj.get(category, []):
                if not isinstance(item, dict):
                    continue
                if item.get("written_to_knowledge") is True:
                    continue
                if (
                    category == "noise_terms"
                    and item.get("review_status") == "noise"
                ) or (
                    category != "noise_terms"
                    and is_accepted_candidate(item)
                    and item.get("review_status") in ["accepted", "modified"]
                    and not is_low_confidence(item.get("confidence"))
                ):
                    item["written_to_knowledge"] = True
                    item["written_at"] = now_text()

    return (
        candidate_obj,
        json.dumps(candidate_obj, ensure_ascii=False, indent=2),
        candidate_table_rows(candidate_obj),
        candidate_progress_markdown(candidate_obj),
        message,
        reviewed_path,
    )

def validate_knowledge_candidates_json(candidates_json: str) -> str:
    try:
        candidate_obj = normalize_knowledge_candidates(json.loads(candidates_json or "{}"))
    except Exception as e:
        traceback.print_exc()
        return f"❌ JSON 格式錯誤：{type(e).__name__}: {str(e)}"
    accepted_count = 0
    low_confidence_count = 0
    for category, items in candidate_obj.items():
        if category == "noise_terms":
            continue
        for item in items:
            if isinstance(item, dict) and item.get("accepted") is True:
                if str(item.get("confidence", "")).strip().lower() in ["低", "low"]:
                    low_confidence_count += 1
                else:
                    accepted_count += 1
    return f"✅ JSON 格式正確。可寫入項目：{accepted_count}；已排除低信心 accepted 項目：{low_confidence_count}。"


def reviewed_knowledge_path(workspace_name: str | None) -> str:
    workspace_name = sanitize_workspace_name(workspace_name)
    return os.path.join(KNOWLEDGE_BASE_DIR, "workspaces", workspace_name, "reviewed_knowledge.md")


def save_reviewed_knowledge(workspace_name: str | None, content: str) -> tuple[str, str]:
    path = reviewed_knowledge_path(workspace_name)
    write_text(path, content or "")
    return f"✅ 已儲存 {path}", path


def knowledge_record_matches_filter(record: dict, category_filter: str = "all") -> bool:
    category_filter = normalize_knowledge_category(category_filter)
    if category_filter == "all":
        return True
    if category_filter == "meeting_memory":
        return record.get("target_file") == "meeting_memory.md"
    return record.get("category") == category_filter


def knowledge_table_rows(records: list[dict], category_filter: str = "all") -> str:
    rows = []
    row_indexes = []
    for index, record in enumerate(records or []):
        if not knowledge_record_matches_filter(record, category_filter):
            continue
        row_indexes.append(index)
        rows.append([
            index + 1,
            record.get("id", ""),
            display_knowledge_category(record.get("category", "")),
            record.get("term", ""),
            record.get("confidence", ""),
            display_knowledge_status(record.get("status", "")),
            record.get("updated_at", ""),
        ])
    return render_html_table(
        ["編號", "ID", "內容類型", "名稱／詞條", "可信程度", "使用狀態", "最後更新"],
        rows,
        "目前篩選條件下沒有結構化知識。",
        row_indexes,
    )


def knowledge_choices(records: list[dict], category_filter: str = "all") -> list[str]:
    choices = []
    for index, record in enumerate(records or []):
        if not knowledge_record_matches_filter(record, category_filter):
            continue
        choices.append(f"{index + 1:03d} | {display_knowledge_category(record.get('category', ''))} | {record.get('term', '')} | {display_knowledge_status(record.get('status', ''))}")
    return choices


def selected_knowledge_index(selector: str | None) -> int | None:
    return selected_candidate_index(selector)


def knowledge_detail_values(records: list[dict], selector: str | None):
    index = selected_knowledge_index(selector)
    if index is None or index < 0 or index >= len(records or []):
        return ("詞彙", "", "", "待確認", "啟用", "", "", "", "")
    record = records[index]
    return (
        display_knowledge_category(record.get("category", "")),
        record.get("term", ""),
        record.get("definition", ""),
        record.get("confidence", "待確認"),
        display_knowledge_status(record.get("status", "active")),
        json.dumps(record.get("source_chunks", []), ensure_ascii=False, indent=2),
        json.dumps(record.get("source_evidence", []), ensure_ascii=False, indent=2),
        record.get("reviewer_note", ""),
        record.get("id", ""),
    )


def load_structured_knowledge_ui(workspace_name: str | None, category_filter: str):
    records = load_structured_knowledge(workspace_name)
    choices = knowledge_choices(records, category_filter or "all")
    selector = choices[0] if choices else None
    category, term, definition, confidence, status, chunks, evidence, note, record_id = knowledge_detail_values(records, selector)
    reviewed_path = sync_structured_knowledge_outputs(workspace_name) if records else reviewed_knowledge_path(workspace_name)
    return (
        records,
        knowledge_table_rows(records, category_filter or "all"),
        gr.update(choices=choices, value=selector),
        category,
        term,
        definition,
        confidence,
        status,
        chunks,
        evidence,
        note,
        record_id,
        read_text(reviewed_path, "# reviewed_knowledge\n\n（尚無結構化知識。）\n"),
        reviewed_path if os.path.exists(reviewed_path) else None,
        knowledge_field_help_text(category, confidence),
        f"已載入 {len(records)} 筆結構化知識。",
    )


def select_knowledge_detail(selector: str, records: list[dict]):
    details = knowledge_detail_values(records or [], selector)
    return (*details, knowledge_field_help_text(details[0], details[3]), "✏️ 已切換知識項目，可直接在下方修改。")


def select_knowledge_from_table(
    records: list[dict],
    category_filter: str,
    evt: gr.EventData,
):
    """使用 HTML 表格列攜帶的穩定索引，切換到完整 records 的正確項目。"""
    raw_index = evt.index
    if isinstance(raw_index, (tuple, list)):
        record_index = raw_index[0]
    else:
        record_index = raw_index

    try:
        record_index = int(record_index)
    except (TypeError, ValueError):
        record_index = -1

    if (
        record_index < 0
        or record_index >= len(records or [])
        or not knowledge_record_matches_filter(
            records[record_index],
            category_filter or "all",
        )
    ):
        details = knowledge_detail_values(records or [], None)
        return (
            gr.update(),
            *details,
            knowledge_field_help_text(details[0], details[3]),
            "⚠️ 無法取得所選資料，請改用下拉選單。",
        )

    record = records[record_index]
    selector = (
        f"{record_index + 1:03d} | "
        f"{display_knowledge_category(record.get('category', ''))} | "
        f"{record.get('term', '')} | "
        f"{display_knowledge_status(record.get('status', ''))}"
    )
    details = knowledge_detail_values(records, selector)
    return (
        gr.update(value=selector),
        *details,
        knowledge_field_help_text(details[0], details[3]),
        f"✏️ 已選取「{record.get('term', '')}」，可直接在下方修改。",
    )


def create_knowledge_record(
    workspace_name: str | None,
    records: list[dict],
    category: str,
    term: str,
    definition: str,
    confidence: str,
    status: str,
    reviewer_note: str,
    category_filter: str,
    aliases=None,
    *,
    embed_inline: bool = True,
):
    """管理者不用等會議分析出候選項目，直接手動把已知的術語/人物/規則等
    寫進知識庫——目的是效率：本來一定要先錄一次會議、AI 從逐字稿認出來
    變成候選、管理者再核准，這筆知識才會存在；很多時候管理者其實一開始
    就知道這些內容，不需要繞這一圈才能讓系統學會。跟 learn_candidate_from_form()
    審核候選項目時一樣，在儲存當下就同步算好向量（不是丟給背景執行緒排隊
    等下一次分析時才補算），管理者存檔後這筆知識立刻就能被下一次會議的
    retrieve_relevant_knowledge() 檢索到，不用再等一輪觸發時機。"""
    records = records or []
    term = (term or "").strip()
    definition = (definition or "").strip()
    if not term:
        return records, knowledge_table_rows(records, category_filter), "❌ 請填寫名稱／詞條。", None
    if not definition:
        return records, knowledge_table_rows(records, category_filter), "❌ 請填寫說明內容，讓後續會議能正確使用這筆知識。", None
    category_key = normalize_knowledge_category(category)
    if category_key not in SIMPLE_CATEGORY_TO_TARGET_FILE or category_key == "noise":
        return records, knowledge_table_rows(records, category_filter), "❌ 請選擇有效的內容類型。", None
    created_at = now_text()
    record = {
        "id": f"{category_key}-{int(time.time() * 1000)}-{abs(hash(term)) % 100000}",
        "workspace": workspace_name or DEFAULT_WORKSPACE,
        "category": category_key,
        "term": term,
        "definition": definition,
        "confidence": confidence or "人工確認",
        "status": normalize_knowledge_status(status) or "active",
        "target_file": SIMPLE_CATEGORY_TO_TARGET_FILE.get(category_key, "meeting_memory.md"),
        "source_meeting": "管理者手動新增",
        "source_date": datetime.now().strftime("%Y-%m-%d"),
        "source_chunks": [],
        "source_evidence": [],
        "reviewer_note": reviewer_note or "",
        "created_at": created_at,
        "updated_at": created_at,
    }
    record_aliases = normalize_aliases(aliases, term)
    if record_aliases:
        record["aliases"] = record_aliases
    if embed_inline:
        try:
            embed_host, _, embed_api_key = get_runtime_ollama_settings()
            ensure_record_embedding(record, OLLAMA_EMBEDDING_MODEL, embed_host, embed_api_key)
        except Exception:
            traceback.print_exc()

    def mutate(fresh_records: list[dict]) -> bool:
        upsert_knowledge_record(fresh_records, record)
        return True

    fresh_records = update_structured_knowledge(workspace_name, mutate)
    reviewed_path = sync_structured_knowledge_outputs(workspace_name)
    return fresh_records, knowledge_table_rows(fresh_records, category_filter or "all"), f"✅ 已新增知識：「{term}」", reviewed_path


BULK_RECORD_LIMIT = 200


def create_knowledge_records_bulk(workspace_name: str | None, items: list[dict]) -> tuple[int, str]:
    """RAG 管理頁把一個檔案切成數段、一次寫進來（每段一筆條目）。回傳 (新增筆數, 訊息)，訊息以「✅」
    開頭代表成功。

    先逐筆檢查完才寫：任何一筆名稱或內容是空的、類型無效，整批都不寫，不留下半份。全部合格後在同一次
    update_structured_knowledge() 裡寫入、只重新產生一次輸出檔。這裡不逐筆算向量（一次幾十筆會拖很久）：
    sync_structured_knowledge_outputs() 會在背景補算所有還沒有向量的知識，跟 create_knowledge_record()
    「向量算失敗留給之後補」是同一條路。

    同分類、同名稱（忽略大小寫）的既有知識由 upsert_knowledge_record() 更新而不是重複新增，所以同一個檔案
    重複放入時，章節標題相同的段落會被更新。"""
    if not items:
        return 0, "❌ 沒有要新增的內容。"
    if len(items) > BULK_RECORD_LIMIT:
        return 0, f"❌ 一次最多新增 {BULK_RECORD_LIMIT} 筆。"
    created_at = now_text()
    stamp = int(time.time() * 1000)
    built: list[dict] = []
    for index, item in enumerate(items, 1):
        item = item if isinstance(item, dict) else {}
        term = str(item.get("term") or "").strip()
        definition = str(item.get("definition") or "").strip()
        if not term:
            return 0, f"❌ 第 {index} 筆沒有名稱／詞條。"
        if not definition:
            return 0, f"❌ 第 {index} 筆（{term}）沒有說明內容。"
        category_key = normalize_knowledge_category(str(item.get("category") or ""))
        if category_key not in SIMPLE_CATEGORY_TO_TARGET_FILE or category_key == "noise":
            return 0, f"❌ 第 {index} 筆（{term}）的內容類型無效。"
        built.append({
            # 序號放進 id：同一毫秒建立多筆時，光靠時間與名稱雜湊有機會撞號而互相覆蓋
            "id": f"{category_key}-{stamp}-{abs(hash(term)) % 100000}-{index}",
            "workspace": workspace_name or DEFAULT_WORKSPACE,
            "category": category_key,
            "term": term,
            "definition": definition,
            "confidence": str(item.get("confidence") or "") or "人工確認",
            "status": normalize_knowledge_status(str(item.get("status") or "")) or "active",
            "target_file": SIMPLE_CATEGORY_TO_TARGET_FILE.get(category_key, "meeting_memory.md"),
            "source_meeting": "管理者手動新增",
            "source_date": datetime.now().strftime("%Y-%m-%d"),
            "source_chunks": [],
            "source_evidence": [],
            "reviewer_note": str(item.get("reviewer_note") or ""),
            "created_at": created_at,
            "updated_at": created_at,
        })

    def mutate(fresh_records: list[dict]) -> bool:
        for record in built:
            upsert_knowledge_record(fresh_records, record)
        return True

    update_structured_knowledge(workspace_name, mutate)
    sync_structured_knowledge_outputs(workspace_name)
    return len(built), f"✅ 已新增 {len(built)} 筆知識"


def save_knowledge_detail(
    workspace_name: str | None,
    records: list[dict],
    selector: str,
    category: str,
    term: str,
    definition: str,
    confidence: str,
    status: str,
    reviewer_note: str,
    category_filter: str,
    aliases=None,
    *,
    embed_inline: bool = True,
):
    records = records or []
    index = selected_knowledge_index(selector)
    if index is None or index < 0 or index >= len(records):
        return records, knowledge_table_rows(records, category_filter), "找不到選取的知識項目。", None

    record_id = records[index].get("id")
    category_key = normalize_knowledge_category(category)
    new_term = term or ""
    new_definition = definition or ""

    # 在鎖外先算好向量：probe 帶著使用者這次提交的 term/definition，
    # embedding_is_stale() 只在文字真的變了才會觸發重算，「有沒有變」跟
    # 「該不該重算」共用同一條判斷，不用另外手寫比較；算失敗時 probe 保留
    # 舊向量與舊 content_hash，等於這筆記錄仍會被判定為 stale，留給下一次
    # backfill 或檢索時重試，不會悄悄留著跟新文字對不上的向量。
    probe = dict(records[index])
    probe["term"] = new_term
    probe["definition"] = new_definition
    if aliases is not None:
        probe["aliases"] = normalize_aliases(aliases, new_term)
    if embed_inline:
        try:
            embed_host, _, embed_api_key = get_runtime_ollama_settings()
            ensure_record_embedding(probe, OLLAMA_EMBEDDING_MODEL, embed_host, embed_api_key)
        except Exception:
            traceback.print_exc()

    updated_at = now_text()

    def mutate(fresh_records: list[dict]) -> bool:
        target_index = index_of_record_id(fresh_records, record_id)
        if target_index is None:
            return False
        fresh_records[target_index]["category"] = category_key
        fresh_records[target_index]["target_file"] = SIMPLE_CATEGORY_TO_TARGET_FILE.get(
            category_key,
            fresh_records[target_index].get("target_file", "meeting_memory.md"),
        )
        fresh_records[target_index]["term"] = new_term
        fresh_records[target_index]["definition"] = new_definition
        if aliases is not None:
            if probe["aliases"]:
                fresh_records[target_index]["aliases"] = probe["aliases"]
            else:
                fresh_records[target_index].pop("aliases", None)
        fresh_records[target_index]["confidence"] = confidence or "待確認"
        fresh_records[target_index]["status"] = normalize_knowledge_status(status)
        fresh_records[target_index]["reviewer_note"] = reviewer_note or ""
        if embed_inline:
            fresh_records[target_index]["embedding"] = probe.get("embedding")
            fresh_records[target_index]["content_hash"] = probe.get("content_hash")
        fresh_records[target_index]["updated_at"] = updated_at
        return True

    fresh_records = update_structured_knowledge(workspace_name, mutate)
    target_index = index_of_record_id(fresh_records, record_id)
    if target_index is None:
        return fresh_records, knowledge_table_rows(fresh_records, category_filter), "找不到選取的知識項目（可能已被其他人刪除）。", None
    reviewed_path = sync_structured_knowledge_outputs(workspace_name)
    return fresh_records, knowledge_table_rows(fresh_records, category_filter or "all"), f"✅ 已儲存：{fresh_records[target_index]['term']}", reviewed_path


def add_alias_to_record(workspace_name: str | None, record_id: str, alias: str) -> tuple[bool, str]:
    """把一個誤聽的寫法記成某個詞條的「常見誤聽（別名）」。重複的別名不會再加；
    回傳 (是否有寫入, 給使用者看的訊息)。向量在鎖外先算好（跟編輯詞條同一套做法）。"""
    alias = " ".join(str(alias or "").split())
    if not alias:
        return False, "❌ 沒有可以加入的別名。"
    outcome: dict = {}

    def probe_record(fresh_records):
        index = index_of_record_id(fresh_records, record_id)
        return None if index is None else dict(fresh_records[index])

    current = probe_record(load_structured_knowledge(workspace_name))
    if current is None:
        return False, "❌ 找不到這個知識項目（可能已被刪除）。"
    new_aliases = normalize_aliases(list(current.get("aliases") or []) + [alias], current.get("term", ""))
    if len(new_aliases) == len(normalize_aliases(current.get("aliases"), current.get("term", ""))):
        return False, f"「{alias}」已經是「{current.get('term', '')}」的別名，或跟詞條本身相同。"
    current["aliases"] = new_aliases
    try:
        embed_host, _, embed_api_key = get_runtime_ollama_settings()
        ensure_record_embedding(current, OLLAMA_EMBEDDING_MODEL, embed_host, embed_api_key)
    except Exception:
        traceback.print_exc()

    def mutate(fresh_records: list[dict]) -> bool:
        target_index = index_of_record_id(fresh_records, record_id)
        if target_index is None:
            return False
        fresh_records[target_index]["aliases"] = new_aliases
        fresh_records[target_index]["embedding"] = current.get("embedding")
        fresh_records[target_index]["content_hash"] = current.get("content_hash")
        fresh_records[target_index]["updated_at"] = now_text()
        outcome["term"] = fresh_records[target_index].get("term", "")
        return True

    update_structured_knowledge(workspace_name, mutate)
    if "term" not in outcome:
        return False, "❌ 找不到這個知識項目（可能已被其他人刪除）。"
    sync_structured_knowledge_outputs(workspace_name)
    return True, f"✅ 已把「{alias}」加為「{outcome['term']}」的別名。"


def set_knowledge_status(workspace_name: str | None, records: list[dict], selector: str, status: str, category_filter: str):
    records = records or []
    index = selected_knowledge_index(selector)
    if index is None or index < 0 or index >= len(records):
        return records, knowledge_table_rows(records, category_filter), "找不到選取的知識項目。", None, status

    record_id = records[index].get("id")
    new_status = normalize_knowledge_status(status)
    updated_at = now_text()

    def mutate(fresh_records: list[dict]) -> bool:
        target_index = index_of_record_id(fresh_records, record_id)
        if target_index is None:
            return False
        fresh_records[target_index]["status"] = new_status
        fresh_records[target_index]["updated_at"] = updated_at
        return True

    fresh_records = update_structured_knowledge(workspace_name, mutate)
    target_index = index_of_record_id(fresh_records, record_id)
    if target_index is None:
        return fresh_records, knowledge_table_rows(fresh_records, category_filter), "找不到選取的知識項目（可能已被其他人刪除）。", None, status
    reviewed_path = sync_structured_knowledge_outputs(workspace_name)
    display_status = display_knowledge_status(fresh_records[target_index]["status"])
    return fresh_records, knowledge_table_rows(fresh_records, category_filter or "all"), f"✅ 已更新狀態：{fresh_records[target_index].get('term', '')} → {display_status}", reviewed_path, display_status


def delete_knowledge_record(workspace_name: str | None, records: list[dict], selector: str, category_filter: str):
    records = records or []
    index = selected_knowledge_index(selector)
    if index is None or index < 0 or index >= len(records):
        return records, knowledge_table_rows(records, category_filter), gr.update(), "找不到選取的知識項目。", None

    record_id = records[index].get("id")
    fallback_term = records[index].get("term", "")
    removed_holder: dict = {}

    def mutate(fresh_records: list[dict]) -> bool:
        target_index = index_of_record_id(fresh_records, record_id)
        if target_index is None:
            return False
        removed_holder["record"] = fresh_records.pop(target_index)
        return True

    fresh_records = update_structured_knowledge(workspace_name, mutate)
    if "record" not in removed_holder:
        return fresh_records, knowledge_table_rows(fresh_records, category_filter), gr.update(), "找不到選取的知識項目（可能已被其他人刪除）。", None
    reviewed_path = sync_structured_knowledge_outputs(workspace_name)
    choices = knowledge_choices(fresh_records, category_filter or "all")
    removed_term = removed_holder["record"].get("term", fallback_term)
    return fresh_records, knowledge_table_rows(fresh_records, category_filter or "all"), gr.update(choices=choices, value=choices[0] if choices else None), f"✅ 已刪除：{removed_term}", reviewed_path
