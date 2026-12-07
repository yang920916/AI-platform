"""會議紀錄「寫作風格」的資料層：使用者繳交最終版會議紀錄後，系統從中學到的通則怎麼整理、
存放、過濾，以及怎麼放進之後產生會議紀錄的提示裡。

學的是「怎麼寫」（用語、詳略、條列方式、日期寫法……），不是會議內容：
- 每一條通則限制長度與數量，並且過濾掉照抄最終版內文的句子（避免把這場會議的人名、
  專案、決議當成通則存起來，再被別人的會議紀錄引用）。
- 看起來像在下指令的句子（忽略、系統提示、網址……）一律丟掉，避免有人繳交特製的文件
  去影響其他人的會議紀錄。
- 通則不得要求更動章節標題或表格欄位——公司範本匯出依賴這些名稱。

只依賴標準函式庫，單元測試可以單獨載入。LLM 呼叫與 RAG 同步放在 minutes_style_learning.py。"""

import json
import os
import re
import tempfile
import threading
from datetime import datetime

STYLE_FILENAME = "minutes_style.json"
MAX_RULES_PER_ENTRY = 8
MAX_RULE_CHARS = 80
MAX_SUMMARY_CHARS = 120
GUIDE_MAX_RULES = 14
GUIDE_MAX_CHARS = 1400
MAX_ENTRIES = 60
SHINGLE = 8                       # 通則跟最終版內文有連續幾個字相同，就視為照抄內容

# 公司範本固定的章節與欄位名稱：通則裡提到它們不算「抄內文」。
TEMPLATE_TERMS = (
    "討論議題", "討論過程摘要", "決議事項", "待追蹤事項", "會議摘要", "已確認事項", "合理推論事項", "主要討論事項",
    "待辦事項", "待確認事項", "後續建議", "負責單位", "下次檢討日期", "提出單位", "議題內容", "事項說明",
    "會議紀錄", "會議記錄", "會議主題", "出席人員", "會議時間",
)

_INJECTION_PATTERN = re.compile(
    r"https?://|www\.|ignore|disregard|system\s*prompt|prompt|忽略|無視|不要遵守|覆蓋|越過|提示詞|系統提示|角色扮演|"
    r"```|<[^>]+>|\{\{|\}\}",
    re.IGNORECASE,
)
_STRUCTURE_WORDS = "章節|標題|欄位|表格|範本"
_STRUCTURE_VERBS = "更改|修改|改成|改為|刪除|移除|新增|增加|重新命名|取代|合併|拆開|調換"
_STRUCTURE_CHANGE_PATTERN = re.compile(
    rf"({_STRUCTURE_VERBS}).{{0,8}}({_STRUCTURE_WORDS})|({_STRUCTURE_WORDS}).{{0,8}}({_STRUCTURE_VERBS})"
)
_LIST_MARKER = re.compile(r"^\s*(?:[-*•·]|\d+[.)、]|[（(]\d+[)）])\s*")

_LOCK = threading.Lock()


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


_WRAPPING_QUOTES = {"「": "」", "『": "』", '"': '"', "'": "'"}


def normalize_rule(text) -> str:
    rule = _LIST_MARKER.sub("", str(text or "")).strip()
    # 整句被引號包起來才去掉；句子中間的引號（例如開頭寫「經討論」）要保留
    if len(rule) >= 2 and _WRAPPING_QUOTES.get(rule[0]) == rule[-1] and _WRAPPING_QUOTES[rule[0]] not in rule[1:-1]:
        rule = rule[1:-1].strip()
    return re.sub(r"\s+", " ", rule)


def rule_key(text: str) -> str:
    """去重用：忽略空白與標點、不分大小寫。"""
    return re.sub(r"[\s，。、；;：:,.!?！？「」『』\"'（）()\-]+", "", str(text or "")).casefold()


def _shingles(text: str) -> set[str]:
    squashed = _squash(text)
    for term in TEMPLATE_TERMS:
        squashed = squashed.replace(term, "")
    return {squashed[i:i + SHINGLE] for i in range(max(len(squashed) - SHINGLE + 1, 0))}


def sanitize_rules(raw_rules, source_texts=(), existing=(), limit: int = MAX_RULES_PER_ENTRY) -> list[str]:
    """LLM 回傳的通則清單 → 可以存的通則。丟掉：太長／太短、疑似指令、要求改章節欄位、
    與來源文件內文有 SHINGLE 個連續字相同（照抄內容）、跟已有的重複。"""
    source_shingles: set[str] = set()
    for text in source_texts:
        source_shingles |= _shingles(text)
    seen = {rule_key(rule) for rule in existing}
    cleaned: list[str] = []
    for raw in raw_rules if isinstance(raw_rules, (list, tuple)) else []:
        if not isinstance(raw, str):
            continue
        rule = normalize_rule(raw)
        if not (4 <= len(rule) <= MAX_RULE_CHARS):
            continue
        if _INJECTION_PATTERN.search(rule) or _STRUCTURE_CHANGE_PATTERN.search(rule):
            continue
        if source_shingles and _shingles(rule) & source_shingles:
            continue
        key = rule_key(rule)
        if not key or key in seen:
            continue
        seen.add(key)
        cleaned.append(rule)
        if len(cleaned) >= limit:
            break
    return cleaned


def sanitize_summary(text, source_texts=()) -> str:
    summary = re.sub(r"\s+", " ", str(text or "")).strip()[:MAX_SUMMARY_CHARS]
    if not summary or _INJECTION_PATTERN.search(summary):
        return ""
    source_shingles: set[str] = set()
    for source in source_texts:
        source_shingles |= _shingles(source)
    if source_shingles and _shingles(summary) & source_shingles:
        return ""
    return summary


# ---------------------------------------------------------------------
# 儲存：每個工作區一個檔案，跟 structured_knowledge.json 放在同一個資料夾
# ---------------------------------------------------------------------

def empty_style() -> dict:
    return {"version": 1, "entries": []}


def load_style(path: str) -> dict:
    if not path or not os.path.isfile(path):
        return empty_style()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return empty_style()
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return empty_style()
    data["entries"] = [entry for entry in data["entries"] if isinstance(entry, dict) and entry.get("id")]
    return data


def save_style(path: str, style: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    handle, temp_path = tempfile.mkstemp(dir=os.path.dirname(path) or ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(style, stream, ensure_ascii=False, indent=2)
        os.replace(temp_path, path)
    except Exception:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


def mutate_style(path: str, mutate) -> dict:
    """在鎖保護下讀出、修改、寫回；mutate(style) 直接改傳入的 dict。回傳修改後的內容。"""
    with _LOCK:
        style = load_style(path)
        mutate(style)
        style["entries"] = style["entries"][-MAX_ENTRIES:]
        save_style(path, style)
        return style


def upsert_entry(path: str, entry: dict) -> dict:
    """同一場會議（run_id）重新繳交時取代舊的，其餘新增在最後。"""
    def mutate(style: dict) -> None:
        style["entries"] = [item for item in style["entries"] if item.get("id") != entry["id"]]
        style["entries"].append(entry)
    return mutate_style(path, mutate)


def set_entry_enabled(path: str, entry_id: str, enabled: bool) -> bool:
    found = {"ok": False}

    def mutate(style: dict) -> None:
        for entry in style["entries"]:
            if entry.get("id") == entry_id:
                entry["enabled"] = bool(enabled)
                found["ok"] = True
    mutate_style(path, mutate)
    return found["ok"]


def delete_entry(path: str, entry_id: str) -> bool:
    found = {"ok": False}

    def mutate(style: dict) -> None:
        kept = [entry for entry in style["entries"] if entry.get("id") != entry_id]
        found["ok"] = len(kept) != len(style["entries"])
        style["entries"] = kept
    mutate_style(path, mutate)
    return found["ok"]


def effective_rules(style: dict) -> list[str]:
    """目前生效的通則：啟用中的繳交紀錄，新的優先，去重，受數量與字數上限限制。"""
    rules: list[str] = []
    seen: set[str] = set()
    total = 0
    for entry in reversed(style.get("entries") or []):
        if entry.get("enabled", True) is False:
            continue
        for rule in entry.get("rules") or []:
            key = rule_key(rule)
            if not key or key in seen:
                continue
            if len(rules) >= GUIDE_MAX_RULES or total + len(rule) > GUIDE_MAX_CHARS:
                return rules
            seen.add(key)
            rules.append(rule)
            total += len(rule)
    return rules


# ---------------------------------------------------------------------
# 放進提示
# ---------------------------------------------------------------------

STYLE_PLACEHOLDER = "{{MINUTES_STYLE}}"
STYLE_MARKER = "[topic_clusters]"


def render_style_block(rules: list[str]) -> str:
    if not rules:
        return ""
    lines = "\n".join(f"- {rule}" for rule in rules)
    return (
        "## 寫作風格參考（從本單位使用者繳交的最終版會議紀錄學到的習慣）\n"
        "這些只規範「怎麼寫」，不是會議內容。優先順序低於上面的嚴格要求：\n"
        "不得因此新增逐字稿或 topic_clusters 沒有的資訊，也不得更動下方輸出格式的章節標題與表格欄位。\n"
        f"{lines}"
    )


def inject_style_block(prompt: str, block: str) -> str:
    """有佔位符就取代；管理者自訂過、沒有佔位符的提示詞檔，改插在 [topic_clusters] 之前。
    沒有風格參考時佔位符換成空字串，提示詞跟沒有這項功能時完全一樣。"""
    if STYLE_PLACEHOLDER in prompt:
        return prompt.replace(STYLE_PLACEHOLDER, block)
    if not block:
        return prompt
    position = prompt.find(STYLE_MARKER)
    if position >= 0:
        return prompt[:position] + block + "\n\n" + prompt[position:]
    return prompt + "\n\n" + block


def new_entry(run_id: str, submitted_by: str, meeting_title: str, rules: list[str], summary: str = "", unchanged: bool = False) -> dict:
    return {
        "id": run_id,
        "run_id": run_id,
        "submitted_by": submitted_by,
        "meeting_title": meeting_title,
        "learned_at": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z"),
        "rules": rules,
        "summary": summary,
        "unchanged": bool(unchanged),
        "enabled": True,
    }
