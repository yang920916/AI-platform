import math
import os
import time
import traceback
from pathlib import Path

import iam_assertion_client
import rag_shadow_query_client

from .config import CONTEXT_DIR, CONTEXT_TEMPLATES, DEFAULT_WORKSPACE, ENABLE_KNOWLEDGE_RETRIEVAL, KNOWLEDGE_BASE_DIR, KNOWLEDGE_RETRIEVAL_TOP_K, KNOWLEDGE_TEMPLATES, LEGACY_DEMO_CONTEXT_MARKERS, LEGACY_DEMO_TOPIC_TERMS, PROMPT_DIR, sanitize_workspace_name
from .run_lifecycle import append_run_event, call_ollama_embeddings
from .knowledge_records import load_structured_knowledge, refresh_workspace_embeddings, render_structured_knowledge_markdown
from .audio_utils import log_debug

# Phase 4 Slice 2：是否讓正式會議流程改用rag-system代表登入使用者查詢，
# 取代本地retrieve_relevant_knowledge()。比照RAG_SHADOW_QUERY_ENABLED同一套
# 命名慣例、同樣直接os.getenv讀，不進app/config.py——避免app/__init__.py的
# import鏈把iam_assertion_client/rag_shadow_query_client繞進循環匯入（見
# rag_shadow_query_client.py開頭說明）。預設false：上線當下、以及之後
# 測試期間，每一行程式碼路徑都跟這次改動前完全一樣。
RAG_REMOTE_QUERY_ENABLED = os.getenv("RAG_REMOTE_QUERY_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
RAG_REMOTE_QUERY_TIMEOUT_SECONDS = int(os.getenv("RAG_REMOTE_QUERY_TIMEOUT_SECONDS", "10"))
# VM上實測發現：rag-system設定的embedding model（nomic-embed-text，經由
# 192.0.2.11:8090這個Gateway）對2080字的中文查詢文字回"the input
# length exceeds the context length"——本機檢索既有的
# KNOWLEDGE_RETRIEVAL_QUERY_CHAR_LIMIT(4000)對這條新的remote路徑太長，
# 這裡另外訂一個保守上限，不動本機檢索原本的行為/常數。800是在「已確認
# 2080會炸」的前提下抓的保守值，留了充分餘裕；之後有更精確的門檻測試
# 結果可以再調整，設計成環境變數就是為了不用改程式碼就能調整。
RAG_REMOTE_QUERY_TEXT_CHAR_LIMIT = int(os.getenv("RAG_REMOTE_QUERY_TEXT_CHAR_LIMIT", "800"))


def ensure_context_pack() -> None:
    for file_name, content in CONTEXT_TEMPLATES.items():
        path = os.path.join(CONTEXT_DIR, file_name)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)


def ensure_knowledge_base() -> None:
    for relative_path, content in KNOWLEDGE_TEMPLATES.items():
        path = os.path.join(KNOWLEDGE_BASE_DIR, relative_path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)


def load_prompt_file(file_name: str, default_content: str) -> str:
    path = os.path.join(PROMPT_DIR, file_name)
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(default_content)
        return default_content
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def load_context_pack(enabled: bool) -> str:
    if not enabled:
        return "（本次未啟用 context_pack。）"
    ensure_context_pack()
    sections = []
    for file_name in ["glossary.md", "people.md", "project_brief.md", "school_units.md", "rules.md"]:
        path = os.path.join(CONTEXT_DIR, file_name)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                content = f.read().strip()
            if any(marker in content for marker in LEGACY_DEMO_CONTEXT_MARKERS):
                log_debug(f"skipped legacy demo context: {path}")
                continue
            sections.append(f"\n## {file_name}\n{content}")
    return "\n".join(sections).strip()


def find_legacy_context_leaks(source_text: str, generated_text: str) -> list[str]:
    """找出只出現在生成結果、卻未出現在本次逐字稿的舊版示範主題。"""
    source_text = str(source_text or "")
    generated_text = str(generated_text or "")
    return [
        term
        for term in LEGACY_DEMO_TOPIC_TERMS
        if term in generated_text and term not in source_text
    ]


def read_markdown_tree(folder: str, title: str) -> str:
    base = Path(folder)
    if not base.exists():
        return f"## {title}\n（未找到資料夾：{folder}）"
    sections = [f"## {title}"]
    for path in sorted(base.rglob("*")):
        if path.is_file() and path.suffix.lower() in [".md", ".txt"]:
            # README 只包含操作說明與範例，不應被模型當成正式知識引用。
            if path.name.lower() == "readme.md":
                continue
            try:
                relative = path.relative_to(base)
                sections.append(f"\n### {relative.as_posix()}\n{path.read_text(encoding='utf-8').strip()}")
            except UnicodeDecodeError:
                sections.append(f"\n### {path.name}\n（檔案不是 UTF-8，已略過。）")
    if len(sections) == 1:
        sections.append("（此知識庫目前沒有 .md 或 .txt 內容。）")
    return "\n".join(sections).strip()


def list_workspace_names() -> list[str]:
    ensure_knowledge_base()
    workspace_root = Path(KNOWLEDGE_BASE_DIR) / "workspaces"
    names = []
    if workspace_root.exists():
        names = sorted(path.name for path in workspace_root.iterdir() if path.is_dir())
    if DEFAULT_WORKSPACE not in names:
        names.insert(0, DEFAULT_WORKSPACE)
    return names or [DEFAULT_WORKSPACE]


def load_knowledge_base(workspace_name: str | None) -> str:
    ensure_knowledge_base()
    workspace_name = sanitize_workspace_name(workspace_name)
    global_text = read_markdown_tree(os.path.join(KNOWLEDGE_BASE_DIR, "global"), "knowledge_base/global")
    workspace_text = read_markdown_tree(
        os.path.join(KNOWLEDGE_BASE_DIR, "workspaces", workspace_name),
        f"knowledge_base/workspaces/{workspace_name}",
    )
    return f"{global_text}\n\n{workspace_text}".strip()


KNOWLEDGE_RETRIEVAL_QUERY_CHAR_LIMIT = 4000


def sample_head_middle_tail(text: str, limit: int) -> str:
    """取代單純的 text[:limit]——長會議只取開頭一段做 query embedding，
    代表性明顯不足：開場往往只是寒暄/議程宣讀，真正的討論、結論與行動項目
    常常落在中段或結尾，只看開頭會讓後段才出現的主題永遠檢索不到對應知識。
    改成頭/中/尾各取一段，仍是同一次 embedding 呼叫、同樣的字元預算，不影響
    3 秒 retrieval budget，但至少讓整份逐字稿的三個位置都有機會影響檢索。"""
    if len(text) <= limit:
        return text
    segment = limit // 3
    middle_start = (len(text) - segment) // 2
    return "\n".join([
        text[:segment],
        text[middle_start:middle_start + segment],
        text[-segment:],
    ])


def cosine_similarity(vector_a: list[float], vector_b: list[float]) -> float:
    if not vector_a or not vector_b or len(vector_a) != len(vector_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vector_a, vector_b))
    norm_a = math.sqrt(sum(a * a for a in vector_a))
    norm_b = math.sqrt(sum(b * b for b in vector_b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def rank_candidates_by_similarity(
    candidates: list[dict], query_embedding: list[float], top_k: int
) -> list[tuple[float, dict]]:
    """依相似度由高到低排序取前 top_k 筆，回傳 (score, record)。從
    retrieve_relevant_knowledge() 原本內嵌的排序邏輯抽出，讓離線比對工具能
    直接拿到結構化資料，不必解析 render_structured_knowledge_markdown() 的
    文字。跟 rag-system/backend/query_service.py 的 score_and_rank() 形狀
    對稱——那邊獨立長出同樣的抽取，代表這是兩邊排序邏輯本來就該有的介面。"""
    scored = [
        (cosine_similarity(query_embedding, record.get("embedding") or []), record)
        for record in candidates
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[:top_k]


def retrieve_relevant_knowledge(
    workspace_name: str | None,
    query_text: str,
    model: str,
    host: str,
    api_key: str | None,
    top_k: int,
    timing_callback=None,
    retrieval_result_callback=None,
) -> str:
    """從工作區的 structured_knowledge.json 依相似度挑出最相關的前 top_k 筆，
    缺向量或內容已變動的記錄會先補算，確認文字相同後才把向量寫回正本。"""
    workspace_name = (workspace_name or DEFAULT_WORKSPACE).strip() or DEFAULT_WORKSPACE

    embed_started = time.time()

    fresh_records = refresh_workspace_embeddings(workspace_name, model, host, api_key)
    candidates = [record for record in fresh_records if record.get("status") == "active"]
    if timing_callback:
        timing_callback("知識檢索向量補算", embed_started, f"active={len(candidates)}")

    if not candidates:
        return render_structured_knowledge_markdown([], include_noise=False)

    query = sample_head_middle_tail((query_text or "").strip(), KNOWLEDGE_RETRIEVAL_QUERY_CHAR_LIMIT)
    if not query:
        return render_structured_knowledge_markdown(candidates[:top_k], include_noise=False)

    scan_started = time.time()
    query_embedding = call_ollama_embeddings(query, model, host, api_key)
    scored = rank_candidates_by_similarity(candidates, query_embedding, top_k)
    top_records = [record for _, record in scored]
    if timing_callback:
        timing_callback("知識檢索相似度掃描", scan_started, f"scored={len(candidates)}")
    if retrieval_result_callback:
        # 這裡一定要自己包try/except，不能靠build_knowledge_context()外層
        # 既有的except——那層的用途是「retrieve_relevant_knowledge本身失敗
        # 時退回整包知識庫」，如果這個側邊callback的呼叫沒有自己隔離例外，
        # callback出的任何小bug都會被外層except攔截，變成100%的正式請求
        # （不是只有抽到樣的少數請求）都被降級成fallback內容，且不會有
        # 明顯錯誤訊息。
        try:
            retrieval_result_callback(workspace_name, query, scored, top_k, (time.time() - scan_started) * 1000)
        except Exception:
            traceback.print_exc()
    return render_structured_knowledge_markdown(top_records, include_noise=False)


def _render_remote_matches(matches: list[dict]) -> str:
    """把 /v1/me/.../query 回傳的 matches 轉成跟
    render_structured_knowledge_markdown() 一致的排版，讓下游LLM prompt
    組裝邏輯（llm_context = f"{context_pack}\\n\\n{knowledge_base}"）不用改。
    metadata的形狀依collection來源不同（mirror過去的有term/definition，
    native建立的只有title/body——見rag-system的native_write_service.py），
    這裡不假設哪一種一定存在，一律以content欄位（兩種來源都一定有）當
    主要內容，metadata裡的term/title只是用來挑一個比較好讀的標題。"""
    if not matches:
        return "# Reviewed Knowledge\n\n（尚無結構化知識。）\n"
    lines = ["# Reviewed Knowledge"]
    for match in matches:
        metadata = match.get("metadata") or {}
        heading = metadata.get("term") or metadata.get("title") or match.get("external_ref", "未命名")
        lines.append(f"\n## {heading}")
        lines.append(f"- score：{match.get('score', 0):.3f}")
        lines.append(f"- content：{match.get('content', '')}")
    return "\n".join(lines).strip() + "\n"


def _document_knowledge_context(actor, full_transcript: str, timing_callback=None) -> str:
    """文件知識庫（RAG 內自建、管理者已對會議系統開放、使用者有權限使用的知識庫）的參考片段。
    是 workspace 知識庫之外「額外」的參考：沒有任何知識庫開放時回空字串、不留紀錄；查不到、
    索引未完成或出錯時只在執行紀錄寫原因，絕不影響 workspace 知識庫與會議處理。"""
    if actor is None:
        return ""
    started = time.time()
    query = sample_head_middle_tail((full_transcript or "").strip(), RAG_REMOTE_QUERY_TEXT_CHAR_LIMIT)
    result = rag_shadow_query_client.fetch_document_knowledge(
        actor.subject_id, actor.session_marker, query, RAG_REMOTE_QUERY_TIMEOUT_SECONDS,
    )
    state = result["state"]
    if state in ("disabled", "none"):
        return ""
    if state == "ok":
        context = rag_shadow_query_client.render_document_matches(result["matches"])
        append_run_event(f"本次參考了文件知識庫：{'、'.join(result['sources'])}（{len(result['matches'])} 段）。")
        if timing_callback:
            timing_callback("文件知識庫查詢", started, f"sources={','.join(result['sources'])}, context_chars={len(context)}")
        return "\n" + context
    reason = {"no_answer": "沒有和這場會議相關的內容", "not_ready": "索引還沒完成"}.get(state, result["reason"] or state)
    append_run_event(f"本次未套用文件知識庫（原因：{reason}）。")
    if timing_callback:
        timing_callback("文件知識庫查詢", started, f"state={state}")
    return ""


def build_knowledge_context(
    workspace_name: str | None,
    full_transcript: str,
    use_knowledge_base: bool,
    model: str,
    host: str,
    api_key: str | None,
    timing_callback=None,
    retrieval_result_callback=None,
    actor=None,
) -> str:
    """會議處理流程實際呼叫的入口：先組出 workspace 自己的知識庫內容（原本的行為，完全不變），
    RAG 遠端查詢開啟時，再接上文件知識庫的參考片段。"""
    context = _build_workspace_knowledge_context(
        workspace_name, full_transcript, use_knowledge_base, model, host, api_key,
        timing_callback, retrieval_result_callback, actor,
    )
    if use_knowledge_base and RAG_REMOTE_QUERY_ENABLED:
        context += _document_knowledge_context(actor, full_transcript, timing_callback)
    return context


def _build_workspace_knowledge_context(
    workspace_name: str | None,
    full_transcript: str,
    use_knowledge_base: bool,
    model: str,
    host: str,
    api_key: str | None,
    timing_callback=None,
    retrieval_result_callback=None,
    actor=None,
) -> str:
    """會議處理流程實際呼叫的入口：決定要用 RAG 檢索還是退回原本整包知識庫。

    Phase 4 Slice 2：RAG_REMOTE_QUERY_ENABLED 開啟時，完全取代本地檢索分支
    （不會落到下面的 ENABLE_KNOWLEDGE_RETRIEVAL），改呼叫rag-system代表
    actor查詢。任何失敗（沒有actor/resolved_collection_id、assertion核發
    失敗、401/403/not_ready/timeout/5xx/網路錯誤——用寬except Exception一次
    接住，因為fail-open承諾必須對任何想像得到的失敗型態都成立）一律回「本次
    未套用知識庫」，絕不呼叫load_knowledge_base()——那是舊的本地exception
    fallback，會讓使用者繞過一個理論上已經生效的ACL、看到完整未授權內容
    （§六.5 fail-closed）。"""
    if not use_knowledge_base:
        return "（本次未啟用 knowledge_base。）"

    if RAG_REMOTE_QUERY_ENABLED:
        assembly_started = time.time()
        collection_id = getattr(actor, "resolved_collection_id", None) if actor else None
        if actor is None or not collection_id or not actor.subject_id or not actor.session_marker:
            reason = "使用者未被授權存取此知識庫"
            append_run_event(f"本次 RAG 查詢未套用知識庫（原因：{reason}）。")
            if timing_callback:
                timing_callback("知識庫內容組裝", assembly_started, "path=remote_unauthorized")
            return f"（本次未套用知識庫：{reason}）"
        try:
            query = sample_head_middle_tail((full_transcript or "").strip(), RAG_REMOTE_QUERY_TEXT_CHAR_LIMIT)
            assertion = iam_assertion_client.fetch_user_assertion(actor.subject_id, actor.session_marker)
            result = rag_shadow_query_client.query_remote_as_user(
                collection_id, query, assertion, KNOWLEDGE_RETRIEVAL_TOP_K, None, RAG_REMOTE_QUERY_TIMEOUT_SECONDS,
            )
            if result.get("state") == "ok":
                context = _render_remote_matches(result.get("matches", []))
                if timing_callback:
                    timing_callback("知識庫內容組裝", assembly_started, f"path=remote_query, context_chars={len(context)}")
                return context
            reason = result.get("state", "unknown")
        except Exception as exc:
            traceback.print_exc()
            reason = f"error:{exc}"
        append_run_event(f"本次 RAG 查詢未套用知識庫（原因：{reason}）。")
        if timing_callback:
            timing_callback("知識庫內容組裝", assembly_started, f"path=remote_unavailable, reason={reason}")
        return f"（本次未套用知識庫：{reason}）"

    if ENABLE_KNOWLEDGE_RETRIEVAL:
        try:
            assembly_started = time.time()
            context = retrieve_relevant_knowledge(
                workspace_name, full_transcript, model, host, api_key, KNOWLEDGE_RETRIEVAL_TOP_K,
                timing_callback, retrieval_result_callback,
            )
            if timing_callback:
                timing_callback("知識庫內容組裝", assembly_started, f"path=retrieval, context_chars={len(context)}")
            return context
        except Exception:
            traceback.print_exc()
            append_run_event("知識檢索失敗，已退回完整知識庫模式。")
            assembly_started = time.time()
            context = load_knowledge_base(workspace_name)
            if timing_callback:
                timing_callback("知識庫內容組裝", assembly_started, f"path=exception_fallback, context_chars={len(context)}")
            return context
    assembly_started = time.time()
    context = load_knowledge_base(workspace_name)
    if timing_callback:
        timing_callback("知識庫內容組裝", assembly_started, f"path=full_dump, context_chars={len(context)}")
    return context


# 語音辨識這一步還沒有逐字稿，沒辦法像 retrieve_relevant_knowledge() 那樣
# 用內容相似度去挑最相關的知識，只能整包塞入這幾個「詞條類」分類——
# rules／meeting_memory／noise 是流程說明或雜訊紀錄，不是需要辨識對的
# 專有名詞，塞進提示沒有幫助，故意排除。
ASR_HOTWORD_CATEGORIES = {"glossary", "people", "organizations", "projects"}
ASR_HOTWORD_TERM_LIMIT = 30
# Whisper 的提示只有約 223 個 token 的預算，中文約 1.1 token／字，超過的部分會被
# 截掉（而且是截掉後面的詞）。字元上限抓 190 字，讓 30 個一般長度的詞剛好放得下。
ASR_HOTWORD_CHAR_LIMIT = 190


def _local_records_allowed(use_knowledge_base: bool, actor=None) -> bool:
    """是否可以直接使用本機工作區的知識庫詞條。RAG 遠端查詢模式下，使用者能看到
    哪些知識由 rag-system 的權限決定：沒有被授權存取這個工作區的 collection 就一律
    不使用（跟 build_knowledge_context() 同一條 fail-closed 規則）；授權通過時，本機
    工作區的詞條就是被鏡像過去的同一份內容。"""
    if not use_knowledge_base:
        return False
    if RAG_REMOTE_QUERY_ENABLED:
        collection_id = getattr(actor, "resolved_collection_id", None) if actor else None
        if actor is None or not collection_id or not actor.subject_id or not actor.session_marker:
            return False
    return True


def records_for_term_matching(workspace_name: str | None, use_knowledge_base: bool, actor=None) -> list[dict]:
    """拿來做「誤聽詞比對」與句子修補依據的知識庫詞條：已啟用、屬於詞彙／人物／
    組織／專案四類。"""
    if not _local_records_allowed(use_knowledge_base, actor):
        return []
    records = load_structured_knowledge(workspace_name or DEFAULT_WORKSPACE)
    return [
        record for record in records
        if isinstance(record, dict) and record.get("status") == "active" and record.get("category") in ASR_HOTWORD_CATEGORIES
    ]


def build_asr_hotword_prompt(workspace_name: str | None, use_knowledge_base: bool, actor=None) -> str:
    """把知識庫裡已核准的詞彙／人物／組織／專案詞條接成一串，當 Whisper 的
    hotwords——只取 term、不含 definition（也不含別名：別名是誤聽的寫法，不能拿來
    引導辨識），比照 Whisper 官方建議的用法（一小串專有名詞列表，不是整段說明文字），
    並限制筆數／長度，避免提示太長反而讓解碼變差。這只是解碼時的軟性偏向，不保證
    會修正辨識，跟辨識後整理逐字稿那層真正核對修正是兩回事。長度超過上限時在詞
    與詞之間截斷，不會把一個詞切成一半。"""
    terms = [str(record.get("term", "")).strip() for record in records_for_term_matching(workspace_name, use_knowledge_base, actor)]
    picked: list[str] = []
    used = 0
    for term in terms:
        if not term:
            continue
        cost = len(term) + (1 if picked else 0)
        if len(picked) >= ASR_HOTWORD_TERM_LIMIT:
            break
        if used + cost > ASR_HOTWORD_CHAR_LIMIT:
            continue
        picked.append(term)
        used += cost
    return "、".join(picked)
