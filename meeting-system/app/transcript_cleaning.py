import json
import os
import re
import time
import traceback
from .config import APP_VERSION, CONFIG_PATH, CONFIG_VALUES, DUPLICATE_SIMILARITY_AUTO_FILTER_THRESHOLD, DUPLICATE_SIMILARITY_WARNING_THRESHOLD, OLLAMA_EMBEDDING_MODEL
from .candidate_review import CATEGORY_TO_SIMPLE, KNOWLEDGE_CANDIDATE_CATEGORIES, candidate_definition, candidate_title, normalize_knowledge_candidates
from .run_lifecycle import append_run_event, call_ollama_api_with_retry, call_ollama_embeddings, current_run_paths, normalize_ollama_host, write_text
from .knowledge_base import cosine_similarity, load_prompt_file
from .knowledge_records import ensure_record_embedding, load_structured_knowledge, update_structured_knowledge
from .audio_utils import log_debug
from .reference_material import merge_knowledge_candidates
from .cleaning_assist import inject_block, uncertain_terms_from
from .term_matching import TermIndex, find_suspected_mishearings, normalize_aliases


DEFAULT_CLEAN_PROMPT = """你正在處理語音辨識逐字稿，內容可能包含錯字、重複句、斷句錯誤、同音誤判與無關閒聊。

請根據「會議背景包」清洗以下逐字稿，並遵守：
1. 修正常見語音辨識錯字。
2. 合併明顯重複句。
3. 保留原意，不可新增逐字稿沒有的資訊。
4. 不確定修正請標示「疑似」。
5. 列出疑似錯字表。
6. 使用台灣繁體中文。

[會議背景包]
{{CONTEXT_PACK}}

[原始逐字稿]
{{TRANSCRIPT}}

請用以下格式輸出：

## cleaned_transcript
（清洗後逐字稿，保留時間戳）

## correction_notes
（疑似錯字、重複句、斷句修正與不確定事項）
"""

DEFAULT_PRECLEAN_SCAN_PROMPT = """你正在處理語音辨識逐字稿，內容可能包含錯字、重複句、斷句錯誤、同音誤判與無關閒聊。

這一步是 Pre-clean Scan，不是正式清洗，也不是摘要。請只掃描本段，抽出可協助後續清洗的一次性線索。

清洗規則背景：
{{CONTEXT_PACK}}

長期知識庫：
{{KNOWLEDGE_BASE}}

本段 ID：{{CHUNK_ID}}

原始逐字稿片段：
{{RAW_CHUNK}}

請嚴格用以下 Markdown 標題輸出，不要加入其他大標題：

## session_glossary
- 詞彙：
  - 可能意思：
  - 依據：
  - 信心：低/中/高

## uncertain_terms
- 詞彙：
  - 原因：
  - 處理建議：保留原詞/疑似某詞/待確認

## people_org_candidates
- 名稱：
  - 類型：人名/組織/學校/單位/待確認
  - 依據：

## number_date_candidates
- 數字或日期：
  - 可能意義：
  - 依據：

限制：
1. 不可新增逐字稿沒有的資訊。
2. 若某詞只出現一次且語意不明，不要硬修，列入 uncertain_terms。
3. 不要把口語內容改成正式會議紀錄。
4. 使用台灣繁體中文。
"""

DEFAULT_DOMAIN_INFERENCE_PROMPT = """你是逐字稿全局主題與語境分析員。請先閱讀整份逐字稿，自由辨識本次內容實際包含的主要議題與領域，供後續所有處理階段使用。

這一步不是摘要，也不能新增逐字稿沒有的內容。
不要使用預先限定的主題清單；會議可能涉及任何產業、專業、組織或日常議題。
請保持精簡，只輸出足以支援後續文字修正的資訊：
- main_topics 最多 5 個。
- 每個主題最多提供 2 條逐字稿依據。
- contextual_corrections 最多 10 組。
- 不要重複說明相同依據，總輸出以 1,500 字以內為原則。

長期知識庫：
{{KNOWLEDGE_BASE}}

整份原始逐字稿：
{{TRANSCRIPT}}

請輸出：

# main_topics_and_domain_context

## main_topics
- 主題：
  - 說明：
  - 逐字稿依據：
  - 信心：低/中/高

## domain_context
- 領域：
  - 子領域：
  - 相關主題：
  - 關鍵詞：
  - 逐字稿依據：
  - 信心：低/中/高

## contextual_corrections
- 原辨識：
  - 建議詞：
  - 所屬主題：
  - 全局語境依據：
  - 局部句子依據：
  - 信心：低/中/高

限制：
1. 必須綜合整份逐字稿判斷，不能只看單一句子。
2. 知識庫只能提供候選修正，最後必須有本次逐字稿的上下文支持。
3. main_topics 可以有一個或多個，數量應由內容決定，不得硬套固定分類。
4. domain_context 必須描述本次逐字稿實際所屬的領域與子領域，不得預設為任何特定產業。
5. 同音詞修正必須同時受到 main_topics、domain_context、局部句子與知識庫支持。
6. 無法判斷時保留原詞並標示待確認。
"""

DEFAULT_CLEAN_CHUNK_PROMPT = """你正在處理語音辨識逐字稿，內容可能包含錯字、重複句、斷句錯誤、同音誤判與無關閒聊。

這一步是 Chunk Cleaning，不是摘要，也不是正式會議紀錄。請只清洗「當前 chunk」，但參考前後文與本次詞彙線索以避免每段各自亂修。

清洗規則：
1. 清洗不是摘要，也不是改寫。
2. 不可新增原文沒有的資訊。
3. 不可把口語內容改成正式會議紀錄。
4. 只修正「高信心、明顯」的語音辨識錯誤、斷句、標點、重複句。
5. 中低信心修正不要直接改 cleaned_chunk，只能列入 correction_notes 的「疑似修正」。
6. 不要把語意不明詞改成抽象概念，例如不得將「夜場生活」直接改成「活動性質」。
7. 不要將口語內容正式化，正式化只允許在 meeting_minutes 階段處理。
8. 每一個重要修正需寫入 correction_notes。
9. 若某詞只出現一次且語意不明，不要硬修，保留並列入 uncertain_terms。
10. 請保留時間戳。
11. 使用台灣繁體中文，避免簡體字。
12. 必須參考「全局主題與領域判斷」處理同音詞；不可只依單句或固定領域分類決定用詞。
13. cleaned_chunk 必須涵蓋當前 raw chunk 的每一個時間戳，不得摘要、截斷或省略後半段。
14. 凡列在 correction_notes「已修正」且信心為高的替換，必須實際套用到 cleaned_chunk 的所有相同原詞；不得只寫修正紀錄卻保留原詞。

全局主題與領域判斷：
{{DOMAIN_CONTEXT}}

會議背景包：
{{CONTEXT_PACK}}

長期知識庫：
{{KNOWLEDGE_BASE}}

本次 session_glossary：
{{SESSION_GLOSSARY}}

本次 uncertain_terms：
{{UNCERTAIN_TERMS}}

前一段 cleaned chunk 最後文字：
{{PREVIOUS_CLEANED_TAIL}}

下一段 raw chunk 前段文字：
{{NEXT_RAW_HEAD}}

{{MISHEARING_HINTS}}

當前 chunk ID：{{CHUNK_ID}}

當前 raw chunk：
{{CURRENT_CHUNK}}

請嚴格用以下格式輸出：

## cleaned_chunk
（只放清洗後的當前 chunk，保留時間戳）

## correction_notes
# {{CHUNK_ID}} correction notes

## 已修正
- 「原詞」→「修正詞」
  - 理由：
  - 信心：高

## 疑似修正
- 「原詞」疑似為「可能修正」
  - 理由：
  - 信心：低/中
  - 處理：未直接改入 cleaned_chunk

## 保留未修正
- 「詞彙」
  - 理由：
  - 處理：保留原詞，列入 uncertain_terms/待人工確認

## 刪除/合併
- 重複句或口頭填充：
  - 處理：
"""

DEFAULT_CLEANING_REPORT_PROMPT = """你是逐字稿清洗品質檢查員。請根據本次 session_glossary、uncertain_terms、people/org/number/date candidates，以及所有 correction notes，產生一致性檢查報告。

這一步不是摘要，不要產生正式會議紀錄，不要新增逐字稿沒有的資訊。

本次 session_glossary：
{{SESSION_GLOSSARY}}

本次 uncertain_terms：
{{UNCERTAIN_TERMS}}

人名/組織候選：
{{PEOPLE_ORG_CANDIDATES}}

數字/日期候選：
{{NUMBER_DATE_CANDIDATES}}

所有 correction notes：
{{CORRECTION_NOTES}}

請輸出 Markdown，包含：

# cleaning_report

## 一致性檢查

## 高信心修正規則

## 疑似但未修正詞彙

## 需要人工確認

## 後續 facts extraction 注意事項
"""

DEFAULT_KNOWLEDGE_CANDIDATES_PROMPT = """你是地端知識庫維護助理。請根據本次會議輸出，提出「候選知識」，供使用者人工審核後才可寫入 knowledge_base。

嚴格限制：
1. 只產生候選項目，不要直接寫入知識庫。
2. 不要把低信心、單次出現且語意不明、疑似語音辨識錯誤的內容放入可接受候選；這類放入 noise_terms。
3. 不得新增逐字稿、topic_clusters 或 meeting_minutes 未提及的資訊。
4. 每個候選項目都要有 source_evidence 與 source_chunks，方便追溯。
5. accepted 預設一律為 false，必須由使用者審核後手動改為 true 才能寫入。
6. 使用台灣繁體中文，避免簡體字。

請輸出合法 JSON，不要加 markdown code fence。欄位必須包含：
{
  "glossary_candidates": [
    {
      "term": "",
      "definition": "",
      "confidence": "中/高",
      "source_chunks": [],
      "source_evidence": [],
      "accepted": false
    }
  ],
  "people_candidates": [
    {
      "name": "",
      "description": "",
      "confidence": "中/高",
      "source_chunks": [],
      "source_evidence": [],
      "accepted": false
    }
  ],
  "organization_candidates": [
    {
      "name": "",
      "description": "",
      "confidence": "中/高",
      "source_chunks": [],
      "source_evidence": [],
      "accepted": false
    }
  ],
  "project_candidates": [
    {
      "name": "",
      "description": "",
      "confidence": "中/高",
      "source_chunks": [],
      "source_evidence": [],
      "accepted": false
    }
  ],
  "rule_candidates": [
    {
      "rule": "",
      "reason": "",
      "confidence": "中/高",
      "source_chunks": [],
      "source_evidence": [],
      "accepted": false
    }
  ],
  "noise_terms": [
    {
      "term": "",
      "reason": "",
      "source_chunks": [],
      "source_evidence": []
    }
  ]
}

[topic_clusters]
{{TOPIC_CLUSTERS}}

[meeting_minutes]
{{MEETING_MINUTES}}

[cleaning_report]
{{CLEANING_REPORT}}
"""

DEFAULT_FACT_PROMPT = """你是會議分析助理。請針對逐字稿片段做「事實抽取」，不要摘要成文章。

背景與規則：
{{CONTEXT_PACK}}

請輸出合法 JSON，不要加 markdown code fence。欄位必須包含：
{
  "chunk_id": "{{CHUNK_ID}}",
  "topics": [],
  "facts": [],
  "numbers": [],
  "people_or_orgs": [],
  "decisions": [],
  "action_items": [
    {
      "item": "",
      "owner": "待確認",
      "contact_target": "",
      "related_units": [],
      "deadline": "未依逐字稿提及",
      "notes": ""
    }
  ],
  "assumptions": [{"text": "", "confidence": "低/中", "reason": ""}],
  "uncertain_terms": [],
  "evidence_quotes": [],
  "forbidden_inferences": []
}

規則：
1. 只根據本段逐字稿與背景包判斷，不可新增逐字稿沒有的資訊。
2. 不要把單次出現且語意不明的詞彙提升為核心議題。
3. 語意不明、疑似 STT 錯誤、閒聊雜訊放入 uncertain_terms。
4. evidence_quotes 請放短原文片段支撐判斷。
5. 不得預測外部單位一定核准、同意、出資或配合；對外部單位結果只能列入 forbidden_inferences 或待確認。
6. action_items.owner 只能是本會議中被指派或可合理歸屬的內部執行者；外部接洽對象放 contact_target，相關單位放 related_units。
7. 若未明確指定內部負責人，owner 填「待確認」。
8. 推測事項不得使用「高」信心描述未來結果。
9. 使用台灣繁體中文，避免簡體字。

[逐字稿片段]
{{TRANSCRIPT_CHUNK}}
"""

DEFAULT_CLUSTER_PROMPT = """你是會議資訊架構師。請整合多個 chunk facts，做議題聚類，並建立足以支撐正式會議紀錄的結構化中間資料。

背景與規則：
{{CONTEXT_PACK}}

請輸出合法 JSON，不要加 markdown code fence。欄位必須包含：
{
  "core_topics": [
    {
      "topic": "",
      "source_chunks": [],
      "confidence": "低/中/高",
      "confirmed_facts": [],
      "decisions": [],
      "action_items": [
        {
          "item": "",
          "owner": "待確認",
          "contact_target": "",
          "related_units": [],
          "deadline": "未依逐字稿提及",
          "notes": ""
        }
      ],
      "assumptions": [{"text": "", "confidence": "低/中", "reason": ""}],
      "open_questions": [],
      "noise_or_uncertain_terms": [],
      "evidence_quotes": [],
      "forbidden_inferences": []
    }
  ],
  "noise_or_stt_errors": [],
  "pending_questions": [],
  "markdown_summary": ""
}

聚類規則：
1. 合併相同或相近議題。
2. 刪除明顯雜訊，不要列入 core_topics。
3. 不要把單次出現且語意不明的詞彙列為核心議題。
4. 優先辨識管理議題，例如青年局補助、預算與票價、遊覽車與交通、住宿與行程、合作學校、報名名額、保險與風險控管、工作分工。
5. 只有當「逐字稿原文」中真的出現語意不明、疑似語音辨識錯誤的詞彙時，才放入 noise_or_stt_errors（例如聽起來像英文縮寫、外來語、或發音相近但語意不通的詞），且該詞必須能在 source_chunks／evidence_quotes 對應到逐字稿原文。不要在逐字稿沒有出現類似內容時，仍輸出範例性質的詞彙。
6. 不得預測外部單位一定核准、同意、出資或配合；對外部單位結果只能列入 open_questions 或 forbidden_inferences。
7. 推測事項不得使用「高」信心描述未來結果，只能使用低/中，且必須保守。
8. action_items 的 owner 只能是本會議中被指派或可合理歸屬的內部執行者；旅行社、Rain、學校、住宿單位、青年局等外部窗口或相關單位不得被寫成 owner。
9. 若逐字稿未明確指定內部負責人，owner 一律填「待確認」；外部窗口寫入 contact_target，學校、旅行社、住宿單位等寫入 related_units。
10. 每個 core topic 的 markdown_summary 必須用 Markdown 呈現下列欄位：source_chunks、confidence、confirmed_facts、decisions、action_items、open_questions、noise_or_uncertain_terms、evidence_quotes、forbidden_inferences。
11. forbidden_inferences 用來記錄不能從逐字稿推出的事項，例如「青年局一定會核准」。
12. 使用台灣繁體中文，避免簡體字。

[chunk facts]
{{FACTS_JSON}}
"""

DEFAULT_FINAL_FROM_CLUSTERS_PROMPT = """你是一位專業會議記錄秘書。請根據 topic_clusters 產生正式會議紀錄。

背景與規則：
{{CONTEXT_PACK}}

嚴格要求：
1. 會議紀錄必須基於 topic_clusters，不要直接根據原始雜訊延伸。
2. 不可新增逐字稿或 topic_clusters 未提及的資訊。
3. 「已確認事項」只能放 topic_clusters.core_topics[].confirmed_facts。
4. 「合理推論事項」只能放 topic_clusters.core_topics[].assumptions，且必須保守；不得把未來外部結果寫成高信心。
5. 不得預測外部單位一定核准、同意、出資或配合；對外部單位結果只能寫「待確認」。
6. 待辦事項負責人只能是本會議中被指派或可合理歸屬的內部執行者；若未明確指定，填「待確認」。
7. 不要把旅行社、Rain、學校、住宿單位、青年局等外部接洽對象或相關單位寫成負責人；請放在備註中的「接洽對象」或「相關單位」。
8. 只保留真正需要確認且與會議主軸相關的待確認事項。
9. 疑似語音辨識錯誤或雜訊不可放入主會議主體。
10. topic_clusters[].forbidden_inferences 中列出的內容不得寫入正文事實或推論。
11. 使用台灣繁體中文，避免簡體字，例如「尽快」應寫為「盡快」。

{{MINUTES_STYLE}}

[topic_clusters]
{{TOPIC_CLUSTERS}}

請依以下格式輸出：

# 正式會議紀錄

## 會議主題

## 會議時間與出席人員

## 會議摘要

## 已確認事項

## 合理推論事項

## 主要討論事項

## 決議事項

## 待辦事項

| 項目 | 負責人 | 期限 | 備註 |
| -- | --- | -- | -- |

## 待確認事項

## 疑似語音辨識錯誤或雜訊

## 後續建議
"""


def yaml_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def save_config_yaml(
    whisper_model: str,
    enable_gpu: bool,
    ollama_host: str,
    ollama_model: str,
    ollama_api_key: str,
    chunk_size: int,
    overlap_size: int,
    enable_context_pack: bool,
    enable_knowledge_base: bool,
    output_debug_files: bool,
) -> str:
    # 保留 UI 尚未提供欄位的進階設定，例如 pipeline_profile、
    # ollama_think 與 whisper_vad_filter，避免按下「儲存」後被整份刪除。
    config = dict(CONFIG_VALUES)
    config.update({
        "app_version": APP_VERSION,
        "whisper_model": whisper_model,
        "enable_gpu": bool(enable_gpu),
        "ollama_host": normalize_ollama_host(ollama_host),
        "ollama_model": ollama_model,
        # 管理者按過一次「儲存」之後就永久記住，容器重啟不用再輸入一次；
        # 呼叫端已經處理過「留空表示不變更」，這裡收到的一定是最終要存的值。
        "ollama_api_key": ollama_api_key or "",
        "chunk_size": int(chunk_size),
        "overlap_size": int(overlap_size),
        "enable_context_pack": bool(enable_context_pack),
        "enable_knowledge_base": bool(enable_knowledge_base),
        "output_debug_files": bool(output_debug_files),
    })
    lines = ["# meeting-demo UI settings"]
    lines.extend(f"{key}: {yaml_scalar(value)}" for key, value in config.items())
    write_text(CONFIG_PATH, "\n".join(lines) + "\n")
    return f"✅ 已儲存設定到 {CONFIG_PATH}"


def strip_markdown_fence(text: str) -> str:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:markdown|md|text)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def extract_markdown_section(text: str, heading: str) -> str:
    cleaned = strip_markdown_fence(text)
    pattern = rf"(?is)(?:^|\n)##\s*{re.escape(heading)}\s*\n(.*?)(?=\n##\s+|\Z)"
    match = re.search(pattern, cleaned)
    if match:
        return match.group(1).strip()
    return ""


def build_section_document(title: str, chunks: list[tuple[str, str]]) -> str:
    parts = [f"# {title}"]
    found = False
    for chunk_id, content in chunks:
        content = content.strip()
        if content:
            found = True
            parts.append(f"\n## {chunk_id}\n{content}")
    if not found:
        parts.append("\n（本次掃描未產生明確項目。）")
    return "\n".join(parts).strip() + "\n"


def split_clean_response(response: str) -> tuple[str, str]:
    marker_notes = "## correction_notes"
    marker_clean = "## cleaned_transcript"
    if marker_notes in response:
        before, after = response.split(marker_notes, 1)
        cleaned = before.replace(marker_clean, "").strip()
        notes = after.strip()
        return cleaned, notes
    return response.strip(), "模型未依格式提供 correction_notes，請人工檢查。"


def split_clean_chunk_response(response: str, chunk_id: str) -> tuple[str, str]:
    cleaned = ""
    notes = ""
    cleaned_marker = "## cleaned_chunk"
    notes_marker = "## correction_notes"
    normalized = strip_markdown_fence(response)
    if notes_marker in normalized:
        before_notes, after_notes = normalized.split(notes_marker, 1)
        notes = after_notes.strip()
        if cleaned_marker in before_notes:
            cleaned = before_notes.split(cleaned_marker, 1)[1].strip()
        else:
            cleaned = before_notes.strip()
    if not cleaned:
        cleaned = extract_markdown_section(normalized, "cleaned_chunk")
    if not cleaned:
        cleaned, notes_fallback = split_clean_response(response)
        notes = notes or notes_fallback
    if not notes:
        notes = f"# {chunk_id} correction notes\n\n模型未依格式提供 correction_notes，請人工檢查。"
    return cleaned.strip(), notes.strip()


TIMESTAMP_LINE_PATTERN = re.compile(
    r"^\[(\d{2}:\d{2}:\d{2})\s*-\s*(\d{2}:\d{2}:\d{2})\]"
)


def ensure_timestamp_coverage(
    raw_chunk: str,
    cleaned_chunk: str,
    notes: str,
    chunk_id: str,
) -> tuple[str, str]:
    """確保清洗結果沒有省略原始逐字稿中的任何時間戳片段。"""
    raw_timestamped = []
    for line in str(raw_chunk or "").splitlines():
        match = TIMESTAMP_LINE_PATTERN.match(line.strip())
        if match:
            raw_timestamped.append((match.group(1), line.strip()))

    if not raw_timestamped:
        return cleaned_chunk, notes

    cleaned_by_start = {}
    cleaned_extra_lines = []
    for line in str(cleaned_chunk or "").splitlines():
        stripped = line.strip()
        match = TIMESTAMP_LINE_PATTERN.match(stripped)
        if match:
            cleaned_by_start[match.group(1)] = stripped
        elif stripped:
            cleaned_extra_lines.append(stripped)

    missing_starts = [
        start
        for start, _raw_line in raw_timestamped
        if start not in cleaned_by_start
    ]
    if not missing_starts:
        return cleaned_chunk, notes

    # 缺少的時間戳先使用原文回填，寧可保留待確認，也不可讓模型刪掉內容。
    merged_lines = [
        cleaned_by_start.get(start, raw_line)
        for start, raw_line in raw_timestamped
    ]
    if cleaned_extra_lines:
        merged_lines.extend(cleaned_extra_lines)

    coverage_note = (
        f"\n\n## 完整性保護\n"
        f"- {chunk_id} 的模型清洗結果漏掉 {len(missing_starts)} 個時間片段，"
        "系統已用原始逐字稿回填。\n"
        f"- 回填起始時間：{', '.join(missing_starts)}"
    )
    return "\n".join(merged_lines), (notes or "") + coverage_note


def apply_confirmed_note_corrections(
    cleaned_chunk: str,
    notes: str,
    chunk_id: str,
) -> tuple[str, str]:
    """把 correction_notes 中已確認為高信心的修正落實到 cleaned_chunk。"""
    notes_text = str(notes or "")
    confirmed_section = extract_markdown_section(notes_text, "已修正")
    if not confirmed_section:
        return cleaned_chunk, notes

    entry_pattern = re.compile(
        r"-\s*[「\"]([^」\"\n]+)[」\"]\s*(?:→|->)\s*"
        r"[「\"]([^」\"\n]+)[」\"]"
        r"(?P<detail>.*?)(?=\n-\s*[「\"]|\n##|\Z)",
        re.DOTALL,
    )
    replacements = []
    for match in entry_pattern.finditer(confirmed_section):
        original = match.group(1).strip()
        corrected = match.group(2).strip()
        detail = match.group("detail")
        if not original or not corrected or original == corrected:
            continue
        if not re.search(r"信心\s*[：:]\s*(?:\*\*)?高", detail):
            continue
        replacements.append((original, corrected))

    if not replacements:
        return cleaned_chunk, notes

    revised = str(cleaned_chunk or "")
    applied = []
    # 先替換較長的原詞，避免短詞提前破壞完整詞彙。
    for original, corrected in sorted(
        set(replacements),
        key=lambda pair: len(pair[0]),
        reverse=True,
    ):
        occurrence_count = revised.count(original)
        if occurrence_count <= 0:
            continue
        revised = revised.replace(original, corrected)
        applied.append((original, corrected, occurrence_count))

    if not applied:
        return cleaned_chunk, notes

    audit_lines = [
        "",
        "## 修正落實檢查",
        f"- {chunk_id} 已驗證 correction_notes 的高信心修正確實寫入 cleaned_chunk。",
    ]
    for original, corrected, count in applied:
        audit_lines.append(
            f"- 「{original}」→「{corrected}」：實際套用 {count} 處。"
        )
    return revised, notes_text.rstrip() + "\n" + "\n".join(audit_lines)


def infer_main_topics_and_domain(
    full_transcript: str,
    knowledge_base: str,
    model_name: str,
    ollama_host: str,
    ollama_api_key: str,
    timing_callback=None,
) -> str:
    prompt = (
        "最高優先指示：請開放式辨識逐字稿的 main_topics 與 "
        "domain_context。不得只在程式、都市、建築或任何預設領域中選擇；"
        "主題與領域必須完全由本次逐字稿證據產生。"
        "輸出必須精簡：main_topics 最多 5 個、每個主題最多 2 條證據、"
        "contextual_corrections 最多 10 組，不得重複內容。\n\n"
        + load_prompt_file(
            "infer_main_topics_and_domain.txt",
            DEFAULT_DOMAIN_INFERENCE_PROMPT,
        )
    )
    started_at = time.time()
    response = call_ollama_api_with_retry(
        prompt
        .replace("{{KNOWLEDGE_BASE}}", knowledge_base)
        .replace("{{TRANSCRIPT}}", full_transcript),
        model_name,
        ollama_host,
        api_key=ollama_api_key,
        timeout=300,
        num_predict_override=650,
    )
    if timing_callback:
        timing_callback(
            "全局主題與領域判斷",
            started_at,
            f"transcript_chars={len(full_transcript)}",
        )
    domain_context = strip_markdown_fence(response).strip()
    run_dir = current_run_paths().run_dir
    write_text(
        os.path.join(run_dir, "main_topics_and_domain_context.md"),
        domain_context,
    )
    # 保留舊檔名，避免既有工具或除錯流程失效。
    write_text(os.path.join(run_dir, "domain_context.md"), domain_context)
    return domain_context


def preclean_scan_transcript(
    full_transcript: str,
    context_pack: str,
    knowledge_base: str,
    model_name: str,
    ollama_host: str,
    ollama_api_key: str,
    chunk_size: int,
    progress,
    status_callback=None,
    timing_callback=None,
) -> dict[str, str]:
    domain_context = infer_main_topics_and_domain(
        full_transcript,
        knowledge_base,
        model_name,
        ollama_host,
        ollama_api_key,
        timing_callback,
    )
    scan_prompt = (
        "以下是閱讀整份逐字稿後得到的 main_topics 與 domain_context。"
        "本段詞彙判斷必須與全局主題一致，但仍以逐字稿證據為準：\n\n"
        f"{domain_context}\n\n"
        "請精簡輸出：每個區段最多列出 10 個真正影響清洗的項目，"
        "不要重複全局主題說明，也不要撰寫摘要。\n\n"
        + load_prompt_file("preclean_scan.txt", DEFAULT_PRECLEAN_SCAN_PROMPT)
    )
    scan_chunks = chunk_text_with_overlap(full_transcript, int(chunk_size), 0)
    collected = {
        "session_glossary": [],
        "uncertain_terms": [],
        "people_org_candidates": [],
        "number_date_candidates": [],
    }

    for idx, chunk in enumerate(scan_chunks):
        chunk_id = f"chunk_{idx + 1:03d}"
        progress(
            0.35 + 0.08 * ((idx + 1) / max(len(scan_chunks), 1)),
            desc=f"2/8 Pre-clean Scan：{idx + 1}/{len(scan_chunks)}",
        )
        if status_callback:
            status_callback(
                "2/8 Pre-clean Scan",
                int(35 + 8 * ((idx + 1) / max(len(scan_chunks), 1))),
                f"掃描逐字稿片段 {idx + 1}/{len(scan_chunks)}，建立本次詞彙與疑似詞清單。",
            )
        log_debug(f"pre-clean scanning {chunk_id}/{len(scan_chunks)}, chars={len(chunk)}")
        call_started = time.time()
        response = call_ollama_api_with_retry(
            scan_prompt
            .replace("{{CONTEXT_PACK}}", context_pack)
            .replace("{{KNOWLEDGE_BASE}}", knowledge_base)
            .replace("{{CHUNK_ID}}", chunk_id)
            .replace("{{RAW_CHUNK}}", chunk),
            model_name,
            ollama_host,
            api_key=ollama_api_key,
            timeout=300,
            num_predict_override=700,
        )
        if timing_callback:
            timing_callback("清洗前掃描", call_started, f"{chunk_id}, chars={len(chunk)}")
        raw_path = write_text(os.path.join(current_run_paths().cleaning_dir, f"preclean_scan_{chunk_id}.md"), strip_markdown_fence(response))
        log_debug(f"wrote pre-clean scan raw: {raw_path}")
        for section_name in collected:
            collected[section_name].append((chunk_id, extract_markdown_section(response, section_name)))

    documents = {
        "domain_context": domain_context,
        "session_glossary": build_section_document("session_glossary", collected["session_glossary"]),
        "uncertain_terms": build_section_document("uncertain_terms", collected["uncertain_terms"]),
        "people_org_candidates": build_section_document("people_org_candidates", collected["people_org_candidates"]),
        "number_date_candidates": build_section_document("number_date_candidates", collected["number_date_candidates"]),
    }
    for file_stem, content in documents.items():
        write_text(os.path.join(current_run_paths().run_dir, f"{file_stem}.md"), content)
    return documents


def clean_transcript_three_stage(
    full_transcript: str,
    context_pack: str,
    knowledge_base: str,
    model_name: str,
    ollama_host: str,
    ollama_api_key: str,
    chunk_size: int,
    progress,
    status_callback=None,
    timing_callback=None,
    assist=None,
) -> tuple[str, str, str, int]:
    """assist 是 cleaning_assist.CleaningAssist：每一段整理前，把「疑似誤聽」與「可能
    不通順的句子」連同知識庫依據提供給 AI（見 inject_block）；沒有就維持原本的行為。"""
    raw_chunks = chunk_text_with_overlap(full_transcript, int(chunk_size), 0)
    if not raw_chunks:
        return "", "未產生可清洗片段。", "# cleaning_report\n\n未產生可清洗片段。", 0

    session_docs = preclean_scan_transcript(
        full_transcript,
        context_pack,
        knowledge_base,
        model_name,
        ollama_host,
        ollama_api_key,
        chunk_size,
        progress,
        status_callback,
        timing_callback,
    )

    clean_prompt = load_prompt_file(
        "clean_chunk_with_context.txt",
        DEFAULT_CLEAN_CHUNK_PROMPT,
    )
    # 舊版 prompt 檔可能尚無 DOMAIN_CONTEXT placeholder，因此同時以前綴注入。
    if "{{DOMAIN_CONTEXT}}" not in clean_prompt:
        clean_prompt = (
            "全局 main_topics 與 domain_context：\n"
            f"{session_docs['domain_context']}\n\n"
            "請綜合整份逐字稿的主要議題、領域與局部語境修正同音詞，"
            "並保留當前 raw chunk 的每一個時間戳，不得截斷或摘要。\n\n"
            + clean_prompt
        )
    cleaned_parts = []
    note_parts = []
    previous_cleaned = ""
    context_window = 800
    uncertain_term_list = uncertain_terms_from(session_docs["uncertain_terms"])

    for idx, chunk in enumerate(raw_chunks):
        chunk_id = f"chunk_{idx + 1:03d}"
        progress(
            0.43 + 0.15 * ((idx + 1) / max(len(raw_chunks), 1)),
            desc=f"3/8 分段清洗逐字稿：{idx + 1}/{len(raw_chunks)}",
        )
        if status_callback:
            status_callback(
                "3/8 分段清洗逐字稿",
                int(43 + 15 * ((idx + 1) / max(len(raw_chunks), 1))),
                f"清洗逐字稿片段 {idx + 1}/{len(raw_chunks)}，保留前後文一致性。",
            )
        log_debug(f"cleaning transcript {chunk_id}/{len(raw_chunks)}, chars={len(chunk)}")
        previous_tail = previous_cleaned[-context_window:] if previous_cleaned else "（無前一段 cleaned chunk）"
        next_head = raw_chunks[idx + 1][:context_window] if idx + 1 < len(raw_chunks) else "（無下一段 raw chunk）"
        hint_block = assist.block_for_chunk(chunk, uncertain_term_list) if assist else ""
        call_started = time.time()
        response = call_ollama_api_with_retry(
            inject_block(clean_prompt, hint_block)
            .replace("{{CONTEXT_PACK}}", context_pack)
            .replace("{{KNOWLEDGE_BASE}}", knowledge_base)
            .replace("{{DOMAIN_CONTEXT}}", session_docs["domain_context"])
            .replace("{{SESSION_GLOSSARY}}", session_docs["session_glossary"])
            .replace("{{UNCERTAIN_TERMS}}", session_docs["uncertain_terms"])
            .replace("{{PREVIOUS_CLEANED_TAIL}}", previous_tail)
            .replace("{{NEXT_RAW_HEAD}}", next_head)
            .replace("{{CHUNK_ID}}", chunk_id)
            .replace("{{CURRENT_CHUNK}}", chunk),
            model_name,
            ollama_host,
            api_key=ollama_api_key,
            timeout=300,
            num_predict_override=6000,
        )
        if timing_callback:
            timing_callback("分段清洗", call_started, f"{chunk_id}, chars={len(chunk)}")
        cleaned_chunk, notes_chunk = split_clean_chunk_response(response, chunk_id)
        cleaned_chunk, notes_chunk = ensure_timestamp_coverage(
            chunk,
            cleaned_chunk,
            notes_chunk,
            chunk_id,
        )
        cleaned_chunk, notes_chunk = apply_confirmed_note_corrections(
            cleaned_chunk,
            notes_chunk,
            chunk_id,
        )
        if assist:
            # 知識庫比對只是建議：AI 如果還是把原詞換掉了，換回原詞（見 CleaningAssist.guard_chunk）
            cleaned_chunk, notes_chunk = assist.guard_chunk(chunk, cleaned_chunk, notes_chunk)
        cleaned_parts.append(cleaned_chunk)
        previous_cleaned = cleaned_chunk
        note_parts.append(notes_chunk)
        write_text(os.path.join(current_run_paths().cleaned_chunks_dir, f"{chunk_id}.txt"), cleaned_chunk + "\n")
        write_text(os.path.join(current_run_paths().correction_notes_dir, f"{chunk_id}.md"), notes_chunk + "\n")

    cleaned_transcript = "\n\n".join(part.strip() for part in cleaned_parts if part.strip()).strip()
    correction_notes = "\n\n".join(part.strip() for part in note_parts if part.strip()).strip()

    progress(0.60, desc="3/8 Merge & Consistency Check")
    if status_callback:
        status_callback("3/8 Merge & Consistency Check", 60, "合併 cleaned chunks，產生 cleaning_report。")
    report_prompt = load_prompt_file("cleaning_report.txt", DEFAULT_CLEANING_REPORT_PROMPT)
    report_started = time.time()
    cleaning_report = call_ollama_api_with_retry(
        report_prompt
        .replace("{{SESSION_GLOSSARY}}", session_docs["session_glossary"])
        .replace("{{UNCERTAIN_TERMS}}", session_docs["uncertain_terms"])
        .replace("{{PEOPLE_ORG_CANDIDATES}}", session_docs["people_org_candidates"])
        .replace("{{NUMBER_DATE_CANDIDATES}}", session_docs["number_date_candidates"])
        .replace("{{CORRECTION_NOTES}}", correction_notes),
        model_name,
        ollama_host,
        api_key=ollama_api_key,
        timeout=300,
        num_predict_override=6000,
    )
    if timing_callback:
        timing_callback("清洗一致性檢查", report_started, "merge consistency check")
    return cleaned_transcript, correction_notes, strip_markdown_fence(cleaning_report), len(raw_chunks)


def chunk_text_with_overlap(text: str, chunk_size: int, overlap: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    chunk_size = max(1, int(chunk_size))
    overlap = max(0, min(int(overlap), chunk_size - 1))
    chunks = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_size)
        if end < len(text):
            newline = text.rfind("\n", start + max(1, chunk_size // 2), end)
            if newline != -1:
                end = newline + 1
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(0, end - overlap)
    return [chunk for chunk in chunks if chunk]


def extract_json_object(text: str) -> dict:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def render_list(items) -> str:
    if not items:
        return "- 無"
    if isinstance(items, str):
        return f"- {items}"
    lines = []
    for item in items:
        if isinstance(item, dict):
            compact = "；".join(f"{key}: {value}" for key, value in item.items() if value not in [None, "", []])
            lines.append(f"- {compact or json.dumps(item, ensure_ascii=False)}")
        else:
            lines.append(f"- {item}")
    return "\n".join(lines)


def render_topic_clusters_markdown(cluster_obj: dict) -> str:
    """給使用者看的「議題與重點」——只保留真的算會議內容的部分（確認事項、
    決議、待確認事項），source_chunks／confidence／noise_or_uncertain_terms／
    evidence_quotes／forbidden_inferences 這些是給 LLM 自我檢查、防止幻覺用
    的內部欄位，不是會議紀錄該有的東西，直接顯示英文欄位名稱使用者也看不
    懂，這裡拿掉。待辦事項已經有獨立的表格（render_action_items_markdown），
    這裡不重複列。cluster_obj 本身（含這些內部欄位）仍然完整保留、傳給
    後續產生正式會議紀錄的步驟，只有這個「顯示給使用者看」的版本被簡化。"""
    core_topics = cluster_obj.get("core_topics", [])
    if not core_topics:
        return "（未產生核心議題，請檢查逐字稿內容是否足夠。）\n"
    parts = []
    for idx, topic in enumerate(core_topics, start=1):
        title = topic.get("topic") or f"議題 {idx}"
        parts.append(f"## {title}")
        confirmed_facts = topic.get("confirmed_facts", topic.get("facts", []))
        if confirmed_facts:
            parts.append(f"**確認事項**\n{render_list(confirmed_facts)}")
        decisions = topic.get("decisions", [])
        if decisions:
            parts.append(f"**決議**\n{render_list(decisions)}")
        open_questions = topic.get("open_questions", [])
        if open_questions:
            parts.append(f"**待確認事項**\n{render_list(open_questions)}")
        if not confirmed_facts and not decisions and not open_questions:
            parts.append("（本議題暫無可歸納的確認事項、決議或待確認事項。）")
    pending = cluster_obj.get("pending_questions", [])
    if pending:
        parts.append(f"## 其他待確認事項\n{render_list(pending)}")
    return "\n\n".join(parts).strip() + "\n"


def extract_uncertain_corrections(correction_notes: str) -> list[dict]:
    """從逐字稿清洗階段產生的 correction_notes.md 裡，只挑出「疑似修正」
    與「保留未修正」這兩類——也就是 AI 信心不到「高」、沒有直接動手改
    逐字稿的部分，值得使用者回頭對照原音檔確認。「已修正」（信心：高）
    已經確實套用到整理後逐字稿了，不需要再另外提醒使用者；「刪除/合併」
    是去掉重複口語贅字，也不需要人工複查。"""
    items: list[dict] = []
    current_section = ""
    current_item: dict | None = None
    for raw_line in (correction_notes or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("## "):
            if current_item:
                items.append(current_item)
                current_item = None
            current_section = line[3:].strip()
            continue
        if current_section not in ("疑似修正", "保留未修正"):
            continue
        # 縮排（改行前有沒有空白）才是分辨「新項目」跟「附屬的理由／信心／
        # 處理說明」的關鍵——兩者 strip() 之後都可能長得像「- xxx」，光看
        # 內容分不出來。
        is_sub_line = raw_line[:1] in (" ", "\t")
        if line.startswith("- ") and not is_sub_line:
            if current_item:
                items.append(current_item)
            current_item = {"term": line[2:].strip(), "reason": ""}
        elif current_item is not None and is_sub_line:
            detail = line[2:].strip() if line.startswith("- ") else line
            if detail.startswith("理由："):
                current_item["reason"] = detail[len("理由："):].strip()
    if current_item:
        items.append(current_item)
    return items


def render_correction_review_markdown(correction_notes: str) -> str:
    """把逐字稿清洗階段的修正紀錄，簡化成使用者看得懂的「建議人工核對」
    清單。原始 correction_notes.md 是給下一步 LLM 對照用的內部紀錄，混雜
    著 cleaned_chunk／uncertain_terms 這類程式變數名稱與大量「已經高信心
    修正好、不用管」的項目，直接整段丟給使用者只會造成困惑；這裡只留下
    真正「AI 沒把握、需要人工確認」的部分，並用完整句子說明原因。"""
    items = extract_uncertain_corrections(correction_notes)
    if not items:
        return ""
    lines = [
        "語音辨識過程中，以下用詞系統沒有把握直接修正，建議對照原始錄音確認正確用字：",
        "",
    ]
    for item in items:
        term = item.get("term", "").strip()
        reason = item.get("reason", "").strip()
        if not term:
            continue
        if reason:
            lines.append(f"- {term}（原因：{reason}）")
        else:
            lines.append(f"- {term}")
    if len(lines) <= 2:
        return ""
    return "\n".join(lines) + "\n"


def filter_out_existing_knowledge(candidate_obj: dict, workspace_name: str) -> dict:
    """候選項目產生後，跟這個工作區「已經確認、正在使用中」的知識庫比對，
    把分類＋名稱都相同（不分大小寫）的候選項目濾掉，避免同一個詞彙在之後
    每一次會議都重複跑出來，讓管理者一直重複審核同一筆早就學過的東西。
    只比對 status=="active" 的知識——已經被標示為不採用／雜訊的詞如果又
    出現，還是讓它進候選區，讓管理者可以重新判斷，而不是被上一次的決定
    永遠卡住。

    noise_terms分類的候選**會**參與比對（跟詞彙/人物/組織/專案/規則分開
    處理）：只比對「詞彙本身完全相同」，不要求分類也相同——LLM把候選分類
    成噪訊詞不代表詞彙真的是雜訊（實測發現：一個早就存在、已核准的詞彙
    "飛騰"，下次會議被LLM判成noise_terms，完全繞過比對），而且詞彙完全
    相同這個訊號本身就很可靠，不需要分類也一致才算數。"""
    existing_records = load_structured_knowledge(workspace_name)
    existing_keys = set()
    existing_terms_any_category = set()
    existing_aliases = set()
    for record in existing_records:
        if not (isinstance(record, dict) and record.get("status") == "active"):
            continue
        term = str(record.get("term", "")).strip().casefold()
        existing_keys.add((str(record.get("category", "")).strip(), term))
        if term:
            existing_terms_any_category.add(term)
        # 已經記錄為某個詞的「常見誤聽（別名）」的寫法，再出現就是重複，不用再審核一次
        existing_aliases.update(alias.casefold() for alias in normalize_aliases(record.get("aliases"), term))
    if not existing_keys:
        return candidate_obj

    filtered = dict(candidate_obj)
    removed_count = 0
    for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
        simple_category = CATEGORY_TO_SIMPLE.get(category, category)
        kept_items = []
        for item in filtered.get(category, []):
            if not isinstance(item, dict):
                kept_items.append(item)
                continue
            title = candidate_title(category, item).strip().casefold()
            if category == "noise_terms":
                is_duplicate = bool(title) and (title in existing_terms_any_category or title in existing_aliases)
            else:
                is_duplicate = bool(title) and ((simple_category, title) in existing_keys or title in existing_aliases)
            if is_duplicate:
                removed_count += 1
                continue
            kept_items.append(item)
        filtered[category] = kept_items
    if removed_count:
        log_debug(f"已濾掉 {removed_count} 筆跟現有知識庫重複的候選項目（workspace={workspace_name}）。")
    return filtered


def flag_mishearing_candidates(candidate_obj: dict, workspace_name: str) -> dict:
    """候選詞如果「唸起來像」知識庫裡某個既有詞（SEQUEL 之於 SQL），就在候選上記
    mishearing_of，審核畫面據此提示「疑似為既有詞的誤聽」並提供一鍵加為別名。
    語意比對看不出這種重複（短詞的向量不可靠），所以改用發音比對；噪訊類（疑似辨識
    錯誤）的候選最常是誤聽，一樣檢查。只有「整個候選詞」都唸得像才標，避免長詞被
    局部誤判；完全相同的寫法與已記錄的別名由 filter_out_existing_knowledge 處理。"""
    records = [r for r in load_structured_knowledge(workspace_name) if isinstance(r, dict) and r.get("status") == "active"]
    index = TermIndex(records)
    if not index:
        return candidate_obj
    squash = lambda text: re.sub(r"\s+", "", str(text or "")).casefold()
    for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
        for item in candidate_obj.get(category, []):
            if not isinstance(item, dict):
                continue
            title = candidate_title(category, item).strip()
            if not title or len(title) > 40:
                continue
            for hit in find_suspected_mishearings(title, index):
                if hit["kind"] != "alias" and squash(hit["span"]) == squash(title):
                    item["mishearing_of"] = {"term": hit["term"], "record_id": hit["record_id"], "kind": hit["kind"]}
                    break
    return candidate_obj


def detect_similar_candidates(
    candidate_obj: dict, workspace_name: str, model: str, host: str, api_key: str | None,
) -> dict:
    """filter_out_existing_knowledge()做完字面完全比對之後，對剩下的候選項目
    做語意相似度比對——用詞不同但意思相同的候選（例如「伺服器維護排程」vs
    「機房伺服器定期維護」）光靠字面比對抓不到，這裡用embedding cosine
    similarity抓，跟retrieve_relevant_knowledge()重用同一套
    cosine_similarity/ensure_record_embedding/call_ollama_embeddings機制，
    不新增新的相似度演算法或Ollama呼叫慣例。

    極高相似度（DUPLICATE_SIMILARITY_AUTO_FILTER_THRESHOLD）直接濾掉候選，
    延續filter_out_existing_knowledge「完全比對就濾掉」的精神，只是把判斷
    放寬到語意幾乎相同；中等相似度（DUPLICATE_SIMILARITY_WARNING_THRESHOLD
    ~AUTO_FILTER之間）保留候選、但附上duplicate_warning讓審核UI標示提醒，
    不自動判斷掉，避免誤殺真正不同但用詞相近的知識。

    noise_terms分類的候選**不**做語意比對（VM實測發現後修正）：噪訊詞
    候選只有詞彙本身（通常2~4個字），要比對時只能用這個短文字算embedding；
    但既有知識的embedding是「詞彙+完整定義」，定義經常是一整段較長的文字
    （例如公司簡介）。短文字對這個embedding model來說資訊量太少，算出來
    的向量容易跟完全不相關的長定義算出異常偏高、沒有實際意義的相似度
    （實測：「蛋糕」「蝴蝶」「倒背」這些完全不相干的詞，都跟某筆公司簡介
    類的既有知識算出92%以上相似度，而「跨部門協調」「資安弱點」這類有
    完整定義的候選語意比對卻相對準確）——這是embedding model對短文字的
    已知限制，不是門檻設錯。noise_terms的重複偵測改成只靠
    filter_out_existing_knowledge()的字面完全比對（已經證實能正確抓到
    「飛騰」「CI」「TSY」這些真實案例的詞彙完全相同情況，而且沒有語意
    比對的誤判風險）。

    候選算出空向量時該筆候選直接保留、跳過比對；向量服務回錯誤時
    call_ollama_embeddings 會拋例外，這時整批候選照原樣保留，不中斷整個
    候選產生流程——這個新功能本身的失敗不該拖垮既有的知識候選產生。第一次
    失敗就停，不再逐筆重試：502 每次要重試約 35 秒。"""
    try:
        return _flag_similar_candidates(candidate_obj, workspace_name, model, host, api_key)
    except Exception:
        traceback.print_exc()
        append_run_event("無法計算向量，這次知識候選略過重複比對，候選全部保留。")
        return candidate_obj


def _flag_similar_candidates(
    candidate_obj: dict, workspace_name: str, model: str, host: str, api_key: str | None,
) -> dict:
    def mutate(fresh_records: list[dict]) -> bool:
        updated = False
        for record in fresh_records:
            if record.get("status") == "active" and ensure_record_embedding(record, model, host, api_key):
                updated = True
        return updated

    fresh_records = update_structured_knowledge(workspace_name, mutate)
    existing_by_category: dict[str, list[dict]] = {}
    for record in fresh_records:
        if isinstance(record, dict) and record.get("status") == "active" and record.get("embedding"):
            existing_by_category.setdefault(str(record.get("category", "")).strip(), []).append(record)
    if not existing_by_category:
        return candidate_obj

    filtered = dict(candidate_obj)
    auto_filtered_count = 0
    for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
        if category == "noise_terms":
            # 語意比對對雜訊詞不可靠（見上面docstring），重複偵測完全交給
            # filter_out_existing_knowledge()的字面完全比對，這裡直接跳過。
            continue
        simple_category = CATEGORY_TO_SIMPLE.get(category, category)
        existing = existing_by_category.get(simple_category, [])
        if not existing:
            continue
        kept_items = []
        for item in filtered.get(category, []):
            if not isinstance(item, dict):
                kept_items.append(item)
                continue
            text = f"{candidate_title(category, item)}\n{candidate_definition(category, item)}".strip()
            if not text:
                kept_items.append(item)
                continue
            candidate_vector = call_ollama_embeddings(text, model, host, api_key)
            if not candidate_vector:
                kept_items.append(item)
                continue
            best_score = 0.0
            best_record = None
            for record in existing:
                score = cosine_similarity(candidate_vector, record["embedding"])
                if score > best_score:
                    best_score, best_record = score, record
            if best_record is not None and best_score >= DUPLICATE_SIMILARITY_AUTO_FILTER_THRESHOLD:
                auto_filtered_count += 1
                continue
            if best_record is not None and best_score >= DUPLICATE_SIMILARITY_WARNING_THRESHOLD:
                item["duplicate_warning"] = {
                    "similar_term": best_record.get("term", ""),
                    "similarity": round(best_score, 3),
                }
            kept_items.append(item)
        filtered[category] = kept_items
    if auto_filtered_count:
        log_debug(f"語意比對後自動濾掉 {auto_filtered_count} 筆高度相似的候選項目（workspace={workspace_name}）。")
    return filtered


def generate_knowledge_candidates(
    cluster_obj: dict,
    final_minutes: str,
    cleaning_report: str,
    model_name: str,
    ollama_host: str,
    ollama_api_key: str,
    workspace_name: str,
    extra_candidates: dict | None = None,
) -> tuple[str, str]:
    """extra_candidates 是程式直接產生、不經 LLM 的候選（目前是會議附件裡、
    逐字稿也有提到的名詞），跟 LLM 提出的候選合併後一起走重複過濾與人工審核。"""
    prompt_template = load_prompt_file("knowledge_candidates.txt", DEFAULT_KNOWLEDGE_CANDIDATES_PROMPT)
    prompt = (
        prompt_template
        .replace("{{TOPIC_CLUSTERS}}", json.dumps(cluster_obj, ensure_ascii=False, indent=2))
        .replace("{{MEETING_MINUTES}}", final_minutes)
        .replace("{{CLEANING_REPORT}}", cleaning_report)
    )
    response = call_ollama_api_with_retry(
        prompt,
        model_name,
        ollama_host,
        api_key=ollama_api_key,
        timeout=300,
        num_predict_override=6000,
    )
    run_dir = current_run_paths().run_dir
    try:
        candidate_obj = normalize_knowledge_candidates(extract_json_object(response))
    except Exception:
        traceback.print_exc()
        candidate_obj = normalize_knowledge_candidates({
            "noise_terms": [{
                "term": "knowledge_candidates JSON 解析失敗",
                "reason": "請查看 outputs/knowledge_candidates_raw.txt",
                "source_chunks": [],
                "source_evidence": [],
            }]
        })
        write_text(os.path.join(run_dir, "knowledge_candidates_raw.txt"), response)
        if extra_candidates:
            candidate_obj = merge_knowledge_candidates(
                candidate_obj,
                filter_out_existing_knowledge(normalize_knowledge_candidates(extra_candidates), workspace_name),
            )
    else:
        if extra_candidates:
            candidate_obj = normalize_knowledge_candidates(merge_knowledge_candidates(candidate_obj, extra_candidates))
        candidate_obj = filter_out_existing_knowledge(candidate_obj, workspace_name)
        try:
            candidate_obj = flag_mishearing_candidates(candidate_obj, workspace_name)
        except Exception:
            traceback.print_exc()          # 這個標示只是輔助審核，失敗不能影響候選產生
        candidate_obj = detect_similar_candidates(candidate_obj, workspace_name, OLLAMA_EMBEDDING_MODEL, ollama_host, ollama_api_key)
    candidate_json = json.dumps(candidate_obj, ensure_ascii=False, indent=2)
    candidate_path = write_text(os.path.join(run_dir, "knowledge_candidates.json"), candidate_json)
    return candidate_json, candidate_path
