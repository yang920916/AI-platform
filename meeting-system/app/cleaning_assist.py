"""整理逐字稿時，用知識庫輔助校正的串接層：

1. 每一段整理前，產生「本段需要特別檢查的句子」提示給 AI：
   - 疑似誤聽：程式依發音比對出「這段字唸起來像知識庫的某個詞」（見 term_matching），
     連同該詞條的定義一起提供，這是修補的主要依據。
   - 可能不通順的句子：AI 先前標為語意不明的詞所在句、語音辨識信心偏低的句子。
     這些句子沒有發音線索時，只是請 AI 特別留意，依既有的知識庫內容與前後文判斷。
     （曾試過依「句子本身內容」用向量另外找知識，但實測現有向量模型分不出相關與不相關
     的詞條，附上去只會是雜訊，所以不做。）
2. 整理完後，逐一核對這些句子實際有沒有被改、改成什麼，產生結果頁用的紀錄。

修正的原則是「完全確定才改」：
- 只有使用者已經在知識庫登錄過的常見誤聽（別名）才算「確定」，由程式在整理前直接
  換成正確寫法（見 kb_corrections），不交給 AI 臨場判斷。結果頁只提醒「系統改了什麼」，
  使用者自行確認、需要的話在會議紀錄裡編輯。
- 其餘（唸法相近、語意不明、辨識信心低）都只是「建議」：提示裡明確要求 AI 不要改這些
  句子的用字，列為疑似修正；萬一 AI 還是改了，整理後由 guard_chunk 還原。
模組不呼叫任何 LLM，也不呼叫向量服務。"""

import json
import os
import re
from datetime import datetime


HINT_MAX_ITEMS = 12                  # 每一段最多放幾條提示，避免干擾 AI
HINT_DEFINITION_CHARS = 60           # 提示裡每個詞條的定義最多放幾個字
LOW_CONFIDENCE_LOGPROB = float(os.getenv("SENTENCE_LOW_CONFIDENCE_LOGPROB", "-1.0"))
SUMMARY_FILENAME = "kb_assist.json"

TIMESTAMP_PREFIX = re.compile(r"^(\[\d{2}:\d{2}:\d{2}\s*-\s*\d{2}:\d{2}:\d{2}\])\s*(.*)$")
UNCERTAIN_TERM_LINE = re.compile(r"^\s*-\s*詞彙\s*[：:]\s*(.+?)\s*$", re.MULTILINE)

KIND_LABELS = {"alias": "已記錄的常見誤聽", "zh_sound": "中文唸法相近", "en_sound": "英文唸法相近"}
SOURCE_LABELS = {"hit": "發音比對", "uncertain": "語意不明", "low_confidence": "辨識信心低"}

HINT_RULES = """## 本段需要特別檢查的句子（程式依知識庫與發音比對整理，僅供參考）
下面每一條，是「可能因語音辨識錯誤而不通順」的句子，或其中有詞唸起來像知識庫的詞。系統無法確定它們真的是錯的，所以這些都只是提醒：
1. 不要改寫這些句子裡被點名的詞，cleaned_chunk 保留原詞（標點、重複句等一般整理照常）。
2. 你認為可能是辨識錯誤的，列入 correction_notes 的「疑似修正」，寫明可能的正確寫法與依據，信心填低或中，處理寫「未直接改入 cleaned_chunk」。
3. 原詞本身合理（確實是另一個詞）的，不必列出。
4. 不可新增逐字稿沒有說到的資訊（人名、數字、事項）。"""


def line_key(line: str) -> str:
    """逐字稿一行的時間戳 "[00:00:05 - 00:00:09]"，沒有時間戳回空字串。"""
    match = TIMESTAMP_PREFIX.match((line or "").strip())
    return re.sub(r"\s+", " ", match.group(1)) if match else ""


def line_text(line: str) -> str:
    match = TIMESTAMP_PREFIX.match((line or "").strip())
    return match.group(2).strip() if match else (line or "").strip()


def replace_span(text: str, span: str, term: str) -> str:
    """把句子裡的 span 換成 term。英文／數字開頭或結尾的詞要整詞比對（SQL 不能換進 MySQL 裡面），
    中文直接取代。"""
    if not span or span == term or span not in text:
        return text
    left = r"(?<![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", span[0]) else ""
    right = r"(?![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", span[-1]) else ""
    if not (left or right):
        return text.replace(span, term)
    return re.sub(left + re.escape(span) + right, lambda _match: term, text)


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def uncertain_terms_from(document: str) -> list[str]:
    """從清洗前掃描的 uncertain_terms 文件取出 AI 認為語意不明的詞。"""
    terms = []
    for match in UNCERTAIN_TERM_LINE.finditer(document or ""):
        term = match.group(1).strip().strip("「」『』\"'")
        if 2 <= len(term) <= 20 and term not in terms:
            terms.append(term)
    return terms


class CleaningAssist:
    """一場會議整理期間共用的狀態：疑似誤聽、知識庫記錄、辨識信心，以及已經標出的句子。"""

    def __init__(self, hits, records=None, line_confidence=None, now=None, certain_hits=None):
        self.hits = list(hits or [])                       # 只是建議的疑似誤聽（會提示 AI、但不准改）
        self.certain_hits = list(certain_hits or [])       # 已確定的（別名），整理前就已換好，這裡只供事後紀錄
        self.records = [r for r in (records or []) if isinstance(r, dict)]
        self.line_confidence = dict(line_confidence or {})
        self.flagged: dict[str, dict] = {}      # 時間戳 → {"line", "sources", "evidence"}
        self._now = now

    def __bool__(self):
        return bool(self.hits or self.certain_hits or self.line_confidence or self.records)

    def _hits_for_lines(self, lines):
        by_line: dict[str, list] = {}
        wanted = {line.strip() for line in lines}
        for hit in self.hits:
            seen_line = hit.get("chunk_line", hit["line"])          # 整理時實際看到的句子（確定的修正已換好）
            if seen_line in wanted:
                by_line.setdefault(seen_line, []).append(hit)
        return by_line

    def block_for_chunk(self, chunk_text: str, uncertain_terms=()) -> str:
        """這一段要附在整理提示裡的提示文字；沒有需要檢查的句子就回空字串。"""
        lines = [line.strip() for line in str(chunk_text or "").splitlines() if line.strip()]
        hits_by_line = self._hits_for_lines(lines)
        items: list[dict] = []
        for line in lines:
            key = line_key(line)
            sources = []
            if line in hits_by_line:
                sources.append("hit")
            text = line_text(line)
            if any(term in text for term in uncertain_terms):
                sources.append("uncertain")
            logprob = self.line_confidence.get(key)
            if logprob is not None and logprob < LOW_CONFIDENCE_LOGPROB:
                sources.append("low_confidence")
            if not sources:
                continue
            evidence = []
            for hit in hits_by_line.get(line, []):
                note = f"「{hit['span']}」唸起來像知識庫的「{hit['term']}」（{KIND_LABELS.get(hit['kind'], '')}）"
                definition = next((str(r.get("definition", "")) for r in self.records if str(r.get("id", "")) == hit["record_id"]), "")
                if definition:
                    note += f"，{hit['term']}：{_short(definition, HINT_DEFINITION_CHARS)}"
                evidence.append({"text": note, "term": hit["term"]})
            items.append({"line": line, "key": key, "sources": sources, "evidence": evidence})
        if not items:
            return ""
        # 有發音線索的優先；其餘（語意不明、辨識信心低）排在後面，名額有限時先捨棄它們
        items.sort(key=lambda item: "hit" not in item["sources"])
        items = items[:HINT_MAX_ITEMS]
        for item in items:
            if item["key"]:
                self.flagged[item["key"]] = {"line": item["line"], "sources": item["sources"], "evidence": item["evidence"]}
        body = []
        for item in sorted(items, key=lambda item: lines.index(item["line"])):
            time_label = item["key"] or "（無時間戳）"
            reasons = "、".join(SOURCE_LABELS[s] for s in item["sources"])
            body.append(f"- {time_label}「{_short(line_text(item['line']), 90)}」（{reasons}）")
            for evidence in item["evidence"]:
                body.append(f"  - {evidence['text']}")
        return HINT_RULES + "\n\n" + "\n".join(body)


    def guard_chunk(self, raw_chunk: str, cleaned_chunk: str, notes: str = "") -> tuple[str, str]:
        """整理後的保護：建議（非確定）的疑似誤聽，AI 如果還是把原詞換成知識庫的詞，換回原詞。
        只處理「原句沒有這個詞、整理後卻出現」的情況（那一定是這次換進去的），句子被整個
        改寫的就不動——使用者可以在結果頁看到並還原。"""
        if not self.hits:
            return cleaned_chunk, notes
        raw_by_key = {line_key(line): line_text(line) for line in str(raw_chunk or "").splitlines() if line_key(line)}
        lines = str(cleaned_chunk or "").splitlines()
        restored: list[tuple[str, str]] = []
        for index, line in enumerate(lines):
            key = line_key(line)
            if not key or key not in raw_by_key:
                continue
            text = line_text(line)
            raw_text = raw_by_key[key]
            original_text = text
            for hit in self.hits:
                if line_key(hit["line"]) != key:
                    continue
                span, term = hit["span"], hit["term"]
                if span in text or term in raw_text or term not in text:
                    continue
                fixed = replace_span(text, term, span)
                if fixed != text:
                    text = fixed
                    restored.append((span, term))
            if text != original_text:
                lines[index] = f"{key} {text}"
        if not restored:
            return cleaned_chunk, notes
        audit = ["", "## 知識庫校正保護", "- 以下只是依發音比對出的建議，系統不確定原詞是錯的，已還原成原詞（改列為建議，由使用者決定要不要套用）："]
        audit.extend(f"- 「{term}」→「{span}」" for span, term in dict.fromkeys(restored))
        return "\n".join(lines), str(notes or "").rstrip() + "\n" + "\n".join(audit)


def _normalize_for_compare(text: str) -> str:
    return re.sub(r"[\s,，。、.．!?！？;；:：「」『』\"']+", "", text or "")


def summarize_effect(raw_transcript: str, cleaned_transcript: str, assist: "CleaningAssist") -> dict:
    """整理完後核對：確定的修正（登錄過的別名）在整理後逐字稿裡是不是真的換成了知識庫的寫法。
    只記錄「系統實際改了」的地方，給結果頁提醒使用者檢查。建議（不確定）的不改，也不列。"""
    cleaned_lines = {line_key(line): line_text(line) for line in (cleaned_transcript or "").splitlines() if line_key(line)}
    items: list[dict] = []
    seen: set[tuple] = set()
    for hit in assist.certain_hits:
        key = line_key(hit["line"])
        span, term = hit["span"], hit["term"]
        if (key, span, term) in seen:
            continue
        seen.add((key, span, term))
        cleaned = cleaned_lines.get(key)
        if cleaned is None or term not in cleaned or (span in cleaned and span not in term):
            continue                                   # 整理後這一句已經不是知識庫的寫法（被改寫了），不算系統改的
        items.append({
            "time": hit["time"], "key": key, "span": span, "term": term,
            "category": hit["category"], "record_id": hit.get("record_id", ""), "kind": hit["kind"],
            "context": _short(line_text(hit["line"]), 90),
        })
    items.sort(key=lambda item: (item["time"], item["span"], item["term"]))
    return {
        "version": 3,
        "generated_at": (assist._now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"),
        "items": items,
        "counts": {"changed": len(items)},
    }


def applied_changes(summary: dict | None) -> list[dict]:
    """結果頁要列出的：系統實際換成知識庫寫法的地方（time、span、term、context）。
    也相容較早版本存下來的結果：第二版有建議與還原狀態，只取確定且已套用的；第一版只取「已修正」。"""
    if not summary:
        return []
    if "items" in summary:
        return [item for item in summary["items"] if item.get("tier", "certain") == "certain" and item.get("applied", True)]
    return [
        {"time": hit.get("time", ""), "span": hit.get("span", ""), "term": hit.get("term", ""), "kind": hit.get("kind", ""), "context": ""}
        for hit in summary.get("hits") or [] if hit.get("status") == "已修正"
    ]


def save_kb_assist_summary(results_dir: str, summary: dict) -> str:
    path = os.path.join(results_dir, SUMMARY_FILENAME)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2)
    return path


def load_kb_assist_summary(results_dir: str) -> dict | None:
    """結果頁用：沒有這個檔案、或裡面沒有任何內容，回傳 None（頁面就不顯示這個區塊）。"""
    path = os.path.join(results_dir or "", SUMMARY_FILENAME)
    if not results_dir or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            summary = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(summary, dict) or not (summary.get("items") or summary.get("hits") or summary.get("repairs")):
        return None
    return summary


def inject_block(prompt: str, block: str, placeholder: str = "{{MISHEARING_HINTS}}", marker: str = "當前 chunk ID") -> str:
    """把提示放進整理提示詞：有佔位符就取代；舊版（管理者自訂過、沒有佔位符）的提示詞檔，
    改插在「當前 chunk ID」之前；兩者都沒有就放最前面。沒有提示時佔位符換成空字串。"""
    if placeholder in prompt:
        return prompt.replace(placeholder, block)
    if not block:
        return prompt
    position = prompt.find(marker)
    if position >= 0:
        return prompt[:position] + block + "\n\n" + prompt[position:]
    return block + "\n\n" + prompt
