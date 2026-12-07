import gradio as gr
import json
import os
import traceback
import uuid
from .config import DEFAULT_WORKSPACE, DUPLICATE_SIMILARITY_AUTO_FILTER_THRESHOLD, DUPLICATE_SIMILARITY_WARNING_THRESHOLD
from .run_lifecycle import admin_view_results_dir, read_text, run_stage_is_active
from .table_render import render_html_table


def normalize_knowledge_candidates(candidate_obj: dict) -> dict:
    categories = [
        "glossary_candidates",
        "people_candidates",
        "organization_candidates",
        "project_candidates",
        "rule_candidates",
        "noise_terms",
    ]
    normalized = {}
    if isinstance(candidate_obj.get("_run"), dict):
        normalized["_run"] = dict(candidate_obj["_run"])
    for category in categories:
        value = candidate_obj.get(category, [])
        normalized[category] = value if isinstance(value, list) else []
    for category in categories[:-1]:
        for item in normalized[category]:
            if isinstance(item, dict):
                item.setdefault("accepted", False)
                item.setdefault("confidence", "待確認")
                if str(item.get("confidence", "")).strip() in ["低", "low", "Low", "LOW"]:
                    item["accepted"] = False
    return normalized


def is_accepted_candidate(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    if item.get("accepted") is not True:
        return False
    return str(item.get("confidence", "")).strip() not in ["低", "low", "Low", "LOW"]


KNOWLEDGE_CANDIDATE_CATEGORIES = [
    "glossary_candidates",
    "people_candidates",
    "organization_candidates",
    "project_candidates",
    "rule_candidates",
    "noise_terms",
]

KNOWLEDGE_TARGET_FILES = [
    "glossary.md",
    "people.md",
    "organizations.md",
    "projects.md",
    "rules.md",
    "meeting_memory.md",
]

CATEGORY_TO_TARGET_FILE = {
    "glossary_candidates": "glossary.md",
    "people_candidates": "people.md",
    "organization_candidates": "organizations.md",
    "project_candidates": "projects.md",
    "rule_candidates": "rules.md",
    "noise_terms": "meeting_memory.md",
}

CATEGORY_TO_SIMPLE = {
    "glossary_candidates": "glossary",
    "people_candidates": "people",
    "organization_candidates": "organizations",
    "project_candidates": "projects",
    "rule_candidates": "rules",
    "noise_terms": "noise",
}

CANDIDATE_CATEGORY_LABELS = {
    "glossary_candidates": "詞彙",
    "people_candidates": "人物",
    "organization_candidates": "組織",
    "project_candidates": "專案",
    "rule_candidates": "規則",
    "noise_terms": "雜訊詞",
}

# 知識候選審核 UI 使用的友善選項。
# Dropdown 使用 (顯示文字, 實際值)，讓一般使用者不必理解內部 JSON key。
CANDIDATE_CATEGORY_CHOICES = [
    ("公司術語／縮寫／專有名詞", "glossary_candidates"),
    ("人物／職稱／角色", "people_candidates"),
    ("公司／部門／外部組織", "organization_candidates"),
    ("專案／產品／活動", "project_candidates"),
    ("規則／流程／固定做法", "rule_candidates"),
    ("辨識錯誤／無須保存", "noise_terms"),
]

CANDIDATE_CATEGORY_HELP = {
    "glossary_candidates": "適合保存公司術語、縮寫、專有名詞與固定用語。後續會議可協助模型正確理解與修正用字。",
    "people_candidates": "適合保存人物姓名、職稱、角色與職責。請避免保存不必要的個人敏感資料。",
    "organization_candidates": "適合保存公司、部門、學校、客戶或合作單位等組織名稱。",
    "project_candidates": "適合保存專案、產品、活動或長期工作項目的名稱與說明。",
    "rule_candidates": "適合保存長期適用的流程、規範、判斷原則或固定做法。",
    "noise_terms": "適合標記語音辨識錯誤、口頭雜訊或不值得長期保存的內容；會記錄到會議記憶，不會成為正式知識。",
}

CONFIDENCE_CHOICES = [
    ("人工已確認（建議）", "人工確認"),
    ("高：AI 很有把握", "高"),
    ("中：仍建議人工確認", "中"),
    ("待確認", "待確認"),
    ("低：不建議直接寫入", "低"),
]

KNOWLEDGE_TARGET_FILE_CHOICES = [
    ("詞彙庫 glossary.md", "glossary.md"),
    ("人物庫 people.md", "people.md"),
    ("組織庫 organizations.md", "organizations.md"),
    ("專案庫 projects.md", "projects.md"),
    ("規則庫 rules.md", "rules.md"),
    ("會議記憶 meeting_memory.md", "meeting_memory.md"),
]

KNOWLEDGE_CATEGORY_LABELS = {
    "all": "全部",
    "glossary": "詞彙",
    "people": "人物",
    "organizations": "組織",
    "projects": "專案",
    "rules": "規則",
    "meeting_memory": "會議記憶",
    "noise": "雜訊",
}

KNOWLEDGE_CATEGORY_REVERSE = {label: key for key, label in KNOWLEDGE_CATEGORY_LABELS.items()}
SIMPLE_CATEGORY_TO_TARGET_FILE = {
    "glossary": "glossary.md",
    "people": "people.md",
    "organizations": "organizations.md",
    "projects": "projects.md",
    "rules": "rules.md",
    "meeting_memory": "meeting_memory.md",
    "noise": "meeting_memory.md",
}

KNOWLEDGE_CATEGORY_CHOICES = [
    ("詞彙：術語、縮寫、專有名詞", "詞彙"),
    ("人物：姓名、職稱、角色", "人物"),
    ("組織：公司、部門、外部單位", "組織"),
    ("專案：產品、活動、長期工作", "專案"),
    ("規則：流程、規範、固定做法", "規則"),
    ("會議記憶：僅供追溯的會議資訊", "會議記憶"),
    ("雜訊：辨識錯誤或無須保存", "雜訊"),
]

KNOWLEDGE_CONFIDENCE_CHOICES = [
    ("人工已確認：內容已由人員核對", "人工確認"),
    ("高：AI 有明確原文依據", "高"),
    ("中：大致合理，仍建議核對", "中"),
    ("待確認：尚未完成核對", "待確認"),
    ("低：依據不足，不建議直接使用", "低"),
]

KNOWLEDGE_CATEGORY_HELP = {
    "glossary": "公司術語、縮寫、專有名詞或固定用語。",
    "people": "人物姓名、職稱、角色或長期職責；請勿保存不必要的個人敏感資料。",
    "organizations": "公司、部門、學校、客戶、供應商或合作單位。",
    "projects": "專案、產品、活動或會持續出現在後續會議中的工作項目。",
    "rules": "長期適用的流程、規範、判斷原則或固定做法。",
    "meeting_memory": "只供追溯本次會議的資訊，不建議當成長期通用知識。",
    "noise": "語音辨識錯誤、口頭雜訊或不值得讓系統長期使用的內容。",
}

REVIEW_STATUS_LABELS = {
    "pending": "待審核",
    "accepted": "接受",
    "rejected": "拒絕",
    "modified": "修改後接受",
    "noise": "雜訊",
}

CANDIDATE_STATUS_FILTER_CHOICES = [
    ("全部", "all"),
    ("待審核", "pending"),
    ("已確認待寫入", "ready"),
    ("已學習", "learned"),
]
CANDIDATE_STATUS_FILTER_KEYS = {value for _label, value in CANDIDATE_STATUS_FILTER_CHOICES}
CANDIDATE_STATUS_BUCKET_LABELS = {
    value: label for label, value in CANDIDATE_STATUS_FILTER_CHOICES if value != "all"
}

KNOWLEDGE_STATUS_LABELS = {
    "active": "啟用",
    "inactive": "停用",
    "rejected": "拒絕",
    "noise": "雜訊",
}

KNOWLEDGE_STATUS_VALUES = list(KNOWLEDGE_STATUS_LABELS.values())
KNOWLEDGE_STATUS_REVERSE = {label: key for key, label in KNOWLEDGE_STATUS_LABELS.items()}


def display_review_status(value: str) -> str:
    return REVIEW_STATUS_LABELS.get(value, value or "待審核")


def display_knowledge_status(value: str) -> str:
    return KNOWLEDGE_STATUS_LABELS.get(value, value or "啟用")


def normalize_knowledge_status(value: str) -> str:
    return KNOWLEDGE_STATUS_REVERSE.get(value, value or "active")


def display_candidate_category(value: str) -> str:
    return CANDIDATE_CATEGORY_LABELS.get(value, value or "")


def display_knowledge_category(value: str) -> str:
    return KNOWLEDGE_CATEGORY_LABELS.get(value, value or "")


def normalize_knowledge_category(value: str) -> str:
    return KNOWLEDGE_CATEGORY_REVERSE.get(value, value or "all")


def knowledge_field_help_text(category: str, confidence: str) -> str:
    category_key = normalize_knowledge_category(category)
    category_help = KNOWLEDGE_CATEGORY_HELP.get(
        category_key,
        "請依這筆內容的實際用途選擇最接近的類型。",
    )
    confidence_help = {
        "人工確認": "已由使用者核對內容，可作為後續會議的正式背景資料。",
        "高": "AI 判斷有明確依據，但仍不等於人工確認。",
        "中": "內容可能正確，使用前建議比對下方原文依據。",
        "低": "依據不足，建議修正、停用或刪除。",
        "待確認": "尚未完成人工核對，建議先檢查名稱、說明與來源依據。",
    }.get(str(confidence or ""), "請依核對結果選擇可信程度。")
    return (
        f"**類型**：{category_help}\n\n"
        f"**可信程度**：{confidence_help}\n\n"
        "**狀態**：啟用會提供給後續會議使用；停用會保留紀錄但不再使用；"
        "拒絕／雜訊表示此筆不應成為正式知識。"
    )


def is_low_confidence(value) -> bool:
    return str(value or "").strip().lower() in ["低", "low", "l"]


def candidate_title(category: str, item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    for key in ["term", "name", "title", "rule"]:
        value = item.get(key)
        if value:
            return str(value)
    if category == "noise_terms":
        return str(item.get("term", "未命名雜訊"))
    return "未命名候選"


def candidate_definition(category: str, item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    for key in ["definition", "description", "reason"]:
        value = item.get(key)
        if value:
            return str(value)
    return ""


def set_candidate_title(category: str, item: dict, value: str) -> None:
    if category in ["glossary_candidates", "noise_terms"]:
        item["term"] = value
    elif category in ["people_candidates", "organization_candidates", "project_candidates"]:
        item["name"] = value
    elif category == "rule_candidates":
        item["rule"] = value
    else:
        item["title"] = value


def set_candidate_definition(category: str, item: dict, value: str) -> None:
    if category == "glossary_candidates":
        item["definition"] = value
    elif category == "rule_candidates":
        item["reason"] = value
    elif category == "noise_terms":
        item["reason"] = value
    else:
        item["description"] = value


def ensure_candidate_review_fields(candidate_obj: dict) -> dict:
    """補齊候選項目在人工審核 UI 所需的欄位。"""
    candidate_obj = normalize_knowledge_candidates(candidate_obj)
    for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
        for item in candidate_obj.get(category, []):
            if not isinstance(item, dict):
                continue

            item.setdefault("candidate_id", uuid.uuid4().hex)
            item.setdefault("ai_category", category)
            item.setdefault("ai_confidence", item.get("confidence", "待確認"))
            item.setdefault("confidence", item.get("ai_confidence", "待確認"))
            item.setdefault("accepted", False)

            # 雜訊候選也先維持待處理，必須由使用者明確確認後才會寫入 meeting_memory。
            if category == "noise_terms":
                item["accepted"] = False
                item.setdefault("review_status", "pending")
            else:
                item.setdefault(
                    "review_status",
                    "accepted" if item.get("accepted") is True else "pending",
                )

            item.setdefault(
                "target_file",
                CATEGORY_TO_TARGET_FILE.get(category, "meeting_memory.md"),
            )
            item.setdefault("reviewer_note", "")
            item.setdefault("source_chunks", [])
            item.setdefault("source_evidence", [])
            item.setdefault("written_to_knowledge", False)
            item.setdefault("written_at", "")
            item.setdefault("knowledge_record_id", "")
            # detect_similar_candidates()（transcript_cleaning.py）設定：
            # {"similar_term": ..., "similarity": 0.0~1.0}，語意相似度落在
            # 警示區間（中等但未達自動濾除門檻）時才會有值；None代表沒有
            # 偵測到疑似重複。setdefault確保這次改動前就已經產生的舊候選
            # 檔案（缺這個欄位）重新載入時不會出錯。
            item.setdefault("duplicate_warning", None)
    return candidate_obj


def prune_rejected_candidates(candidate_obj: dict) -> dict:
    """不採用的候選項目直接從清單中刪除，不再只是標記狀態長期堆在清單裡。
    這裡在每次讀取候選檔時都順手清一次，除了讓拒絕動作立即生效，也一併
    清掉這個規則上線前就已經標成 rejected、但當時還沒被刪除的舊資料。"""
    for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
        candidate_obj[category] = [
            item
            for item in candidate_obj.get(category, [])
            if not (isinstance(item, dict) and item.get("review_status") == "rejected")
        ]
    return candidate_obj


def remove_candidate_item(candidate_obj: dict, category: str, item: dict) -> None:
    candidate_id = item.get("candidate_id")
    candidate_obj[category] = [
        existing
        for existing in candidate_obj.get(category, [])
        if not (isinstance(existing, dict) and existing.get("candidate_id") == candidate_id)
    ]


def normalize_candidate_category(value: str | None) -> str:
    value = str(value or "").strip()
    if value in KNOWLEDGE_CANDIDATE_CATEGORIES:
        return value
    reverse = {label: key for key, label in CANDIDATE_CATEGORY_LABELS.items()}
    return reverse.get(value, "glossary_candidates")


def candidate_action_status(category: str, item: dict) -> str:
    if item.get("written_to_knowledge") is True:
        return "✅ 已讓系統學習"

    status = item.get("review_status", "pending")
    if status == "rejected":
        return "🚫 不採用"
    if status in ["accepted", "modified"] and item.get("accepted") is True:
        return "🟦 已確認，尚未寫入"
    if status == "noise":
        return "🧹 已確認為雜訊，尚未寫入"
    if category == "noise_terms":
        return "🟠 疑似辨識錯誤，待確認"
    return "🟡 待處理"


def candidate_status_bucket(item: dict) -> str:
    """把候選項目歸類成審核佇列篩選／進度統計共用的四種狀態之一。"""
    if item.get("written_to_knowledge") is True:
        return "learned"
    status = item.get("review_status", "pending")
    if status == "rejected":
        return "rejected"
    if status in ["accepted", "modified", "noise"] and (
        item.get("accepted") is True or status == "noise"
    ):
        return "ready"
    return "pending"


def candidate_is_pending_review(item: dict) -> bool:
    return candidate_status_bucket(item) == "pending"


def candidate_progress_markdown(candidate_obj: dict) -> str:
    rows = flatten_candidates(candidate_obj)
    total = len(rows)
    counts = {"learned": 0, "rejected": 0, "ready": 0, "pending": 0}
    for _index, _category, item in rows:
        counts[candidate_status_bucket(item)] += 1

    return (
        "### 審核進度\n"
        f"**共 {total} 筆**　｜　✅ 已學習 **{counts['learned']}**　｜　"
        f"🟦 已確認待寫入 **{counts['ready']}**　｜　🟡 待處理 **{counts['pending']}**　｜　"
        f"🚫 不採用 **{counts['rejected']}**\n\n"
        "> 不必等所有項目都處理完。修正一筆後，可以直接按「儲存並讓系統學習本筆」。"
    )


def candidate_selector_label(index: int, category: str, item: dict) -> str:
    title = candidate_title(category, item)
    return (
        f"{index + 1:03d} | {candidate_action_status(category, item)} | "
        f"{title} | {display_candidate_category(category)}"
    )


def flatten_candidates(candidate_obj: dict) -> list[tuple[int, str, dict]]:
    rows = []
    index = 0
    for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
        for item in candidate_obj.get(category, []):
            if isinstance(item, dict):
                rows.append((index, category, item))
                index += 1
    return rows


def mishearing_label(item: dict) -> str:
    """候選詞「唸起來像」既有詞（見 flag_mishearing_candidates）的提示文字。"""
    target = item.get("mishearing_of")
    if not isinstance(target, dict) or not target.get("term"):
        return ""
    return f"⚠️ 疑似為既有詞「{target['term']}」的誤聽（唸法相近），可直接加為它的別名"


def duplicate_warning_label(item: dict) -> str:
    warning = item.get("duplicate_warning")
    if not isinstance(warning, dict) or not warning.get("similar_term"):
        return mishearing_label(item)
    similarity_percent = round(float(warning.get("similarity", 0)) * 100)
    return f"⚠️ 疑似重複（跟「{warning['similar_term']}」相似度{similarity_percent}%）"


# duplicate_warning只會落在DUPLICATE_SIMILARITY_WARNING_THRESHOLD(0.85)~
# AUTO_FILTER_THRESHOLD(0.95)這個區間（更高的在detect_similar_candidates()
# 就已經被自動濾掉，根本不會出現在這張表上），這裡用區間中點再分兩階
# 色調：越接近自動濾除門檻（更可能真的是重複）用紅色警示，區間下半段
# （比較邊緣、比較可能只是用詞剛好接近）用黃色提醒，不是另外發明新的
# 相似度分級邏輯。
_DUPLICATE_WARNING_MIDPOINT = (DUPLICATE_SIMILARITY_WARNING_THRESHOLD + DUPLICATE_SIMILARITY_AUTO_FILTER_THRESHOLD) / 2
_DUPLICATE_ROW_STYLE_HIGH = "background-color:#f8d7da;color:#5b1f26;border-left:4px solid #dc3545;--accent-2:#006c7c;"
_DUPLICATE_ROW_STYLE_LOW = "background-color:#fff3cd;color:#4d3b00;border-left:4px solid #e0a800;--accent-2:#006c7c;"


def duplicate_warning_row_style(item: dict) -> str:
    warning = item.get("duplicate_warning")
    if not isinstance(warning, dict) or not warning.get("similar_term"):
        return _DUPLICATE_ROW_STYLE_LOW if mishearing_label(item) else ""
    similarity = float(warning.get("similarity", 0))
    return _DUPLICATE_ROW_STYLE_HIGH if similarity >= _DUPLICATE_WARNING_MIDPOINT else _DUPLICATE_ROW_STYLE_LOW


def candidate_table_rows(candidate_obj: dict) -> str:
    rows = []
    row_indexes = []
    row_styles = []
    for index, category, item in flatten_candidates(candidate_obj):
        row_indexes.append(index)
        row_styles.append(duplicate_warning_row_style(item))
        rows.append([
            index + 1,
            candidate_title(category, item),
            display_candidate_category(category),
            item.get("ai_confidence", item.get("confidence", "待確認")),
            candidate_action_status(category, item),
            "是" if item.get("written_to_knowledge", False) else "否",
            duplicate_warning_label(item),
        ])
    return render_html_table(
        ["編號", "候選內容", "目前分類", "AI 把握度", "處理狀態", "已寫入", "疑似重複"],
        rows,
        "尚未載入候選項目。",
        row_indexes,
        row_styles,
    )


def candidate_choices(candidate_obj: dict) -> list[str]:
    return [
        candidate_selector_label(index, category, item)
        for index, category, item in flatten_candidates(candidate_obj)
    ]


def selected_candidate_index(selector: str | None) -> int | None:
    if not selector:
        return None
    try:
        return int(str(selector).split("|", 1)[0].strip()) - 1
    except (TypeError, ValueError):
        return None


def get_candidate_by_index(
    candidate_obj: dict,
    index: int | None,
) -> tuple[str | None, dict | None]:
    if index is None:
        return None, None
    for row_index, category, item in flatten_candidates(candidate_obj):
        if row_index == index:
            return category, item
    return None, None


def find_selector_for_candidate_id(candidate_obj: dict, candidate_id: str) -> str | None:
    for index, category, item in flatten_candidates(candidate_obj):
        if str(item.get("candidate_id", "")) == str(candidate_id):
            return candidate_selector_label(index, category, item)
    return None


def parse_candidates_text(candidates_text: str) -> dict:
    return ensure_candidate_review_fields(json.loads(candidates_text or "{}"))


def candidate_category_help_text(category: str | None) -> str:
    category = normalize_candidate_category(category)
    return (
        f"**目前分類：{display_candidate_category(category)}**  \n"
        f"{CANDIDATE_CATEGORY_HELP.get(category, '')}"
    )


def first_candidate_detail(candidate_obj: dict):
    choices = candidate_choices(candidate_obj)
    selector = choices[0] if choices else None
    return (selector, *candidate_detail_values(candidate_obj, selector))


def candidate_detail_values(candidate_obj: dict, selector: str | None):
    category, item = get_candidate_by_index(
        candidate_obj,
        selected_candidate_index(selector),
    )
    if not category or not item:
        return (
            "glossary_candidates",
            "",
            "",
            "待確認",
            False,
            "待審核",
            "glossary.md",
            "",
            "",
            "",
        )
    return (
        category,
        candidate_title(category, item),
        candidate_definition(category, item),
        item.get("confidence", "待確認"),
        bool(item.get("accepted", False)),
        display_review_status(item.get("review_status", "pending")),
        item.get(
            "target_file",
            CATEGORY_TO_TARGET_FILE.get(category, "meeting_memory.md"),
        ),
        json.dumps(item.get("source_chunks", []), ensure_ascii=False, indent=2),
        json.dumps(item.get("source_evidence", []), ensure_ascii=False, indent=2),
        item.get("reviewer_note", ""),
    )


def load_candidate_review_ui(candidates_text: str):
    try:
        candidate_obj = parse_candidates_text(candidates_text)
    except Exception as e:
        traceback.print_exc()
        empty = ensure_candidate_review_fields({})
        return (
            empty,
            [],
            gr.update(choices=[], value=None),
            "glossary_candidates",
            "",
            "",
            "待確認",
            False,
            "待審核",
            "glossary.md",
            "",
            "",
            "",
            candidate_category_help_text("glossary_candidates"),
            candidate_progress_markdown(empty),
            f"❌ JSON 格式錯誤：{type(e).__name__}: {str(e)}",
        )

    (
        selector,
        category,
        title,
        definition,
        confidence,
        accepted,
        review_status,
        target_file,
        chunks,
        evidence,
        note,
    ) = first_candidate_detail(candidate_obj)

    total = len(flatten_candidates(candidate_obj))
    run_meta = candidate_obj.get("_run", {})
    source_line = ""
    if run_meta:
        source_line = (
            f"  \n**來源會議：** {run_meta.get('meeting_title') or '未填寫'}　"
            f"｜ **音檔：** {run_meta.get('audio_file') or '未知'}　"
            f"｜ **工作區：** {run_meta.get('workspace') or DEFAULT_WORKSPACE}　"
            f"｜ **產生時間：** {run_meta.get('generated_at') or '未知'}　"
            f"｜ **執行編號：** `{run_meta.get('run_id') or '舊格式無編號'}`"
        )
    return (
        candidate_obj,
        candidate_table_rows(candidate_obj),
        gr.update(choices=candidate_choices(candidate_obj), value=selector),
        category,
        title,
        definition,
        confidence,
        accepted,
        review_status,
        target_file,
        chunks,
        evidence,
        note,
        candidate_category_help_text(category),
        candidate_progress_markdown(candidate_obj),
        (
            f"✅ 已載入 {total} 筆候選項目。"
            "請點擊上方列表任一列，或使用下拉選單切換要處理的項目。"
            f"{source_line}"
        ),
    )


def load_candidate_review_shared_output():
    """載入與最新共享執行相符的候選檔，避免管理者誤審上一場會議。"""
    results_dir = admin_view_results_dir()
    candidates_path = os.path.join(results_dir, "knowledge_candidates.json")
    candidates_text = read_text(candidates_path, "")
    if not candidates_text.strip():
        result = list(load_candidate_review_ui("{}"))
        result[-1] = f"⚠️ 尚未找到 {candidates_path}；請等待使用者的會議分析完成後再載入。"
        return tuple(result)

    try:
        candidate_payload = json.loads(candidates_text)
        status_payload = json.loads(read_text(os.path.join(results_dir, "run_status.json"), "{}"))
    except Exception as exc:
        result = list(load_candidate_review_ui("{}"))
        result[-1] = f"❌ 無法核對最新分析與候選資料：{type(exc).__name__}: {exc}"
        return tuple(result)

    candidate_run = candidate_payload.get("_run", {})
    candidate_run_id = str(candidate_run.get("run_id", "")).strip()
    status_run_id = str(status_payload.get("run_id", "")).strip()
    if candidate_run_id and status_run_id and candidate_run_id != status_run_id:
        result = list(load_candidate_review_ui("{}"))
        result[-1] = (
            "⛔ 候選資料不是目前最新會議的結果，已停止載入。  \n"
            f"最新會議：{status_payload.get('meeting_title') or '未填寫'} "
            f"(`{status_run_id}`)  \n"
            f"候選來源：{candidate_run.get('meeting_title') or '未填寫'} "
            f"(`{candidate_run_id}`)"
        )
        return tuple(result)

    result = list(load_candidate_review_ui(candidates_text))
    if not candidate_run_id:
        result[-1] += (
            "  \n⚠️ 這是舊格式候選檔，沒有執行編號，無法完成跨會議核對。"
            "重新啟動 Gateway 並重新分析後，新結果會自動附上來源會議與執行編號。"
        )
    return tuple(result)


def load_admin_live_status():
    """提供管理者跨瀏覽器監看目前共享 Pipeline 狀態。"""
    status_json_path = os.path.join(admin_view_results_dir(), "run_status.json")
    if not os.path.exists(status_json_path):
        return "### 共享執行狀態\n尚未執行會議分析。"
    try:
        payload = json.loads(read_text(status_json_path, "{}"))
    except Exception:
        return "### 共享執行狀態\n⚠️ 無法解析目前的執行狀態檔。"
    if not run_stage_is_active(payload):
        return "### 共享執行狀態\n目前沒有工作在執行。"
    stage = str(payload.get("stage", "未知階段"))
    progress = int(payload.get("progress_percent", 0) or 0)
    message = str(payload.get("message", "")).replace("\n", " ")
    identity = (
        f"  \n**來源會議：** {payload.get('meeting_title') or '未填寫'}　"
        f"｜ **工作區：** {payload.get('workspace') or DEFAULT_WORKSPACE}　"
        f"｜ **執行編號：** `{payload.get('run_id') or '舊格式無編號'}`"
    )
    return (
        "### 共享執行狀態\n"
        f"**{stage}｜{progress}%**  \n"
        f"{message or '目前沒有狀態訊息。'}"
        f"{identity}"
    )


def select_candidate_detail(selector: str, candidate_obj: dict):
    candidate_obj = ensure_candidate_review_fields(candidate_obj or {})
    details = candidate_detail_values(candidate_obj, selector)
    category = details[0]
    return (
        *details,
        candidate_category_help_text(category),
        "已切換候選項目。請直接在下方欄位修正內容。",
    )


def select_candidate_from_table(candidate_obj: dict, evt: gr.EventData):
    candidate_obj = ensure_candidate_review_fields(candidate_obj or {})
    raw_index = evt.index
    if isinstance(raw_index, (tuple, list)):
        row_index = raw_index[0]
    else:
        row_index = raw_index

    try:
        row_index = int(row_index)
    except (TypeError, ValueError):
        row_index = None

    category, item = get_candidate_by_index(candidate_obj, row_index)
    if not category or not item:
        details = candidate_detail_values(candidate_obj, None)
        return (
            gr.update(),
            *details,
            candidate_category_help_text(details[0]),
            "⚠️ 無法取得所選資料，請改用下拉選單。",
        )

    selector = candidate_selector_label(row_index, category, item)
    details = candidate_detail_values(candidate_obj, selector)
    return (
        gr.update(value=selector),
        *details,
        candidate_category_help_text(category),
        f"✏️ 已選取「{candidate_title(category, item)}」，可直接在下方修改。",
    )


def next_pending_candidate(candidate_obj: dict):
    candidate_obj = ensure_candidate_review_fields(candidate_obj or {})
    target_selector = None
    for index, category, item in flatten_candidates(candidate_obj):
        if item.get("written_to_knowledge") is True:
            continue
        if item.get("review_status") == "rejected":
            continue
        target_selector = candidate_selector_label(index, category, item)
        break

    details = candidate_detail_values(candidate_obj, target_selector)
    if not target_selector:
        return (
            gr.update(),
            *details,
            candidate_category_help_text(details[0]),
            "🎉 目前沒有尚待處理的候選項目。",
        )

    return (
        gr.update(value=target_selector),
        *details,
        candidate_category_help_text(details[0]),
        "已切換到下一筆尚待處理的候選項目。",
    )


def _move_candidate_category(
    candidate_obj: dict,
    old_category: str,
    item: dict,
    new_category: str,
) -> None:
    if new_category == old_category:
        return

    remove_candidate_item(candidate_obj, old_category, item)
    candidate_obj.setdefault(new_category, []).append(item)


def _apply_candidate_form(
    candidate_obj: dict,
    selector: str,
    selected_category: str,
    title: str,
    definition: str,
    confidence: str,
    target_file: str,
    reviewer_note: str,
):
    candidate_obj = ensure_candidate_review_fields(candidate_obj or {})
    old_category, item = get_candidate_by_index(
        candidate_obj,
        selected_candidate_index(selector),
    )
    if not old_category or not item:
        return candidate_obj, None, None, None, False

    candidate_id = item.get("candidate_id", "")
    new_category = normalize_candidate_category(selected_category)
    old_default_target = CATEGORY_TO_TARGET_FILE.get(
        old_category,
        "meeting_memory.md",
    )
    new_default_target = CATEGORY_TO_TARGET_FILE.get(
        new_category,
        "meeting_memory.md",
    )

    before = (
        old_category,
        candidate_title(old_category, item),
        candidate_definition(old_category, item),
        str(item.get("confidence", "待確認")),
        str(item.get("target_file", old_default_target)),
        str(item.get("reviewer_note", "")),
    )

    _move_candidate_category(candidate_obj, old_category, item, new_category)
    set_candidate_title(new_category, item, str(title or "").strip())
    set_candidate_definition(new_category, item, str(definition or "").strip())
    item["confidence"] = str(confidence or "待確認").strip()

    target_file = str(target_file or "").strip()
    if not target_file or (
        new_category != old_category and target_file == old_default_target
    ):
        target_file = new_default_target
    item["target_file"] = target_file
    item["reviewer_note"] = str(reviewer_note or "").strip()

    after = (
        new_category,
        candidate_title(new_category, item),
        candidate_definition(new_category, item),
        str(item.get("confidence", "待確認")),
        str(item.get("target_file", new_default_target)),
        str(item.get("reviewer_note", "")),
    )
    changed = before != after

    if changed:
        item["accepted"] = False
        item["review_status"] = "pending"
        item["written_to_knowledge"] = False
        item["written_at"] = ""

    selector = find_selector_for_candidate_id(candidate_obj, candidate_id)
    return candidate_obj, selector, new_category, item, changed


def save_candidate_from_form(
    candidate_obj: dict,
    selector: str,
    selected_category: str,
    title: str,
    definition: str,
    confidence: str,
    target_file: str,
    reviewer_note: str,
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
            False,
            "待審核",
            "meeting_memory.md",
            candidate_category_help_text("glossary_candidates"),
        )

    message = (
        f"✅ 已儲存「{candidate_title(category, item)}」的修改。"
        "目前尚未寫入知識庫；確認內容正確後，請按「儲存並讓系統學習本筆」。"
    )
    if not changed:
        message = "ℹ️ 本筆內容沒有變更。若要寫入知識庫，請按「儲存並讓系統學習本筆」。"

    return (
        candidate_obj,
        json.dumps(candidate_obj, ensure_ascii=False, indent=2),
        candidate_table_rows(candidate_obj),
        gr.update(choices=candidate_choices(candidate_obj), value=new_selector),
        candidate_progress_markdown(candidate_obj),
        message,
        bool(item.get("accepted", False)),
        display_review_status(item.get("review_status", "pending")),
        item.get("target_file", CATEGORY_TO_TARGET_FILE.get(category, "meeting_memory.md")),
        candidate_category_help_text(category),
    )


def reject_candidate_from_form(
    candidate_obj: dict,
    selector: str,
    selected_category: str,
    title: str,
    definition: str,
    confidence: str,
    target_file: str,
    reviewer_note: str,
):
    (
        candidate_obj,
        new_selector,
        category,
        item,
        _changed,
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
            False,
            "待審核",
            candidate_category_help_text("glossary_candidates"),
        )

    if item.get("written_to_knowledge") is True:
        return (
            candidate_obj,
            json.dumps(candidate_obj, ensure_ascii=False, indent=2),
            candidate_table_rows(candidate_obj),
            gr.update(choices=candidate_choices(candidate_obj), value=new_selector),
            candidate_progress_markdown(candidate_obj),
            (
                "⚠️ 這筆已經寫入知識庫。若要撤回，請到「知識庫管理」停用或刪除該筆知識。"
            ),
            bool(item.get("accepted", False)),
            display_review_status(item.get("review_status", "pending")),
            candidate_category_help_text(category),
        )

    title_for_message = candidate_title(category, item)
    remove_candidate_item(candidate_obj, category, item)
    return (
        candidate_obj,
        json.dumps(candidate_obj, ensure_ascii=False, indent=2),
        candidate_table_rows(candidate_obj),
        gr.update(choices=candidate_choices(candidate_obj), value=None),
        candidate_progress_markdown(candidate_obj),
        f"🚫 已標記「{title_for_message}」為不採用，並從候選清單中刪除。",
        False,
        "拒絕",
        candidate_category_help_text(category),
    )


def reject_pending_candidates_review(candidate_obj: dict) -> tuple[dict, int]:
    """把目前仍是「待審核」的候選項目一次全部標成不採用並直接刪除，方便
    管理者在跳著審核時快速清空還沒處理的項目——已經被人工處理過的項目
    （不論是確認，或已寫入知識庫）都維持原狀，不會被這個動作覆蓋掉。回傳
    的數量交給呼叫端組訊息，因為這個動作可能一次橫跨好幾次分析的候選
    檔案，只有呼叫端知道要不要把好幾次的數量合併成一句話。"""
    candidate_obj = ensure_candidate_review_fields(candidate_obj or {})
    rejected_count = 0
    for category in KNOWLEDGE_CANDIDATE_CATEGORIES:
        kept_items = []
        for item in candidate_obj.get(category, []):
            if isinstance(item, dict) and candidate_is_pending_review(item):
                rejected_count += 1
                continue
            kept_items.append(item)
        candidate_obj[category] = kept_items

    return candidate_obj, rejected_count
