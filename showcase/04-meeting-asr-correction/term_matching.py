"""依「發音」比對知識庫詞彙：找出逐字稿裡「寫法不同、但唸起來像知識庫某個詞」的片段。

語音辨識常把詞聽成唸法相近的字（SQL→SEQUEL、Oracle→Orocle、待辦→代辦），
這些詞明明已經在知識庫裡，系統卻不知道。這裡用發音而不是字面或語意去比：

- 中文：逐字比對無聲調拼音，容許台灣華語常見的混淆（zh/z、ch/c、sh/s、
  n/l、in/ing、en/eng…）。兩個字的短詞只接受唸法完全相同的，避免誤認。
- 英文：比對「去掉母音後的子音骨架」（SQL＝SEQUEL＝skl、Oracle＝Orocle＝orkl），
  或拼字只差一兩個字母；也處理拆開的字母（S Q L）與相鄰兩個字併成一詞
  （My SEQUEL → MySQL）。
- 別名：知識庫詞條的「常見誤聽（別名）」直接字面命中。

比對結果只是「提示」，是否修正由整理逐字稿的 AI 看上下文決定；這個模組
不修改任何文字。拼音套件（pypinyin）沒裝時，中文發音比對自動停用，英文與
別名比對照常運作，不會讓分析失敗。

模組只依賴標準函式庫（pypinyin 在需要時才匯入），單元測試可以單獨載入。"""

import os
import re
from collections import defaultdict
from functools import lru_cache

try:  # 沒裝時只停用中文發音比對
    from pypinyin import Style, pinyin as _pinyin
except Exception:  # pragma: no cover - 取決於部署環境
    _pinyin = None
    Style = None

MISHEARING_MATCH_ENABLED = os.getenv("MISHEARING_MATCH_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
# 中文多字詞的相似度門檻；愈高愈嚴格（預設偏嚴格，寧可少報）。
MISHEARING_MATCH_THRESHOLD = float(os.getenv("MISHEARING_MATCH_THRESHOLD", "0.85"))
# 比對哪幾類知識（規則類不比對）。
MATCH_CATEGORIES = {"glossary", "people", "organizations", "projects"}
MAX_ALIASES = 20
MAX_ALIAS_LENGTH = 40
MAX_HITS = 400

TIMESTAMP_LINE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\s*-\s*(\d{2}:\d{2}:\d{2})\]\s*(.*)$")
CJK_RUN = re.compile(r"[㐀-鿿]+")
PURE_CJK = re.compile(r"^[㐀-鿿]{2,}$")
LATIN_TERM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .\-+#/]*$")
LATIN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*")

_INITIALS = ["zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l", "g", "k", "h", "j", "q", "x", "r", "z", "c", "s", "y", "w"]
_CONFUSABLE_INITIALS = [{"zh", "z"}, {"ch", "c"}, {"sh", "s"}, {"n", "l"}, {"f", "h"}, {"r", "l"}, {"r", "z"}]
_CONFUSABLE_FINALS = [{"in", "ing"}, {"en", "eng"}, {"an", "ang"}, {"ian", "iang"}, {"uan", "uang"}, {"un", "ong"}, {"ie", "ue"}, {"i", "ü"}]


def phonetic_available() -> bool:
    return _pinyin is not None


# ---------------------------------------------------------------------
# 別名
# ---------------------------------------------------------------------

def normalize_aliases(value, term: str = "") -> list[str]:
    """把表單文字（以、，,；;換行分隔）或清單整理成乾淨的別名清單：去空白、
    去重（不分大小寫）、排除跟詞條本身相同的、限制數量與長度。"""
    if isinstance(value, str):
        parts = re.split(r"[、，,；;\n\r]+", value)
    elif isinstance(value, (list, tuple, set)):
        parts = [str(item) for item in value]
    else:
        parts = []
    seen = {str(term or "").strip().casefold()}
    aliases: list[str] = []
    for part in parts:
        alias = " ".join(str(part).split())
        if not alias or len(alias) > MAX_ALIAS_LENGTH or alias.casefold() in seen:
            continue
        seen.add(alias.casefold())
        aliases.append(alias)
        if len(aliases) >= MAX_ALIASES:
            break
    return aliases


# ---------------------------------------------------------------------
# 中文：拼音
# ---------------------------------------------------------------------

def _split_syllable(syllable: str) -> tuple[str, str]:
    for initial in _INITIALS:
        if syllable.startswith(initial) and len(syllable) > len(initial):
            return initial, syllable[len(initial):]
    return "", syllable


def _union_find(pairs):
    parent: dict = {}

    def find(item):
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for pair in pairs:
        first, *rest = list(pair)
        for other in rest:
            parent[find(first)] = find(other)
    return find


_initial_class = _union_find(_CONFUSABLE_INITIALS)
_final_class = _union_find(_CONFUSABLE_FINALS)


@lru_cache(maxsize=None)
def _readings(char: str) -> tuple:
    if _pinyin is None:
        return (char,)
    options = _pinyin(char, style=Style.NORMAL, heteronym=True, errors=lambda c: [c])[0]
    return tuple(option.replace("v", "ü") for option in options)


def _syllable_similarity(first: str, second: str) -> float:
    if first == second:
        return 1.0
    initial_a, final_a = _split_syllable(first)
    initial_b, final_b = _split_syllable(second)
    initials_match = initial_a == initial_b or any({initial_a, initial_b} <= group for group in _CONFUSABLE_INITIALS)
    finals_match = final_a == final_b or any({final_a, final_b} <= group for group in _CONFUSABLE_FINALS)
    if initials_match and finals_match:
        return 0.85   # 只差一組台灣華語常見的混淆
    if initials_match or finals_match:
        return 0.45
    return 0.0


@lru_cache(maxsize=None)
def _char_similarity(first: str, second: str) -> float:
    if first == second:
        return 1.0
    return max(_syllable_similarity(a, b) for a in _readings(first) for b in _readings(second))


@lru_cache(maxsize=None)
def _syllable_classes(char: str) -> frozenset:
    """索引用：這個字所有讀音的（聲母群, 韻母群）。群內是可混淆的集合，所以
    索引篩出來的候選一定包含所有「相似度 ≥0.85」的字（之後仍用完整相似度驗證）。"""
    classes = set()
    for reading in _readings(char):
        initial, final = _split_syllable(reading)
        classes.add((_initial_class(initial), _final_class(final)))
    return frozenset(classes)


# ---------------------------------------------------------------------
# 英文：發音骨架
# ---------------------------------------------------------------------

def _skeleton(word: str) -> str:
    """去掉母音的子音骨架（類似 metaphone 的簡化版）：SQL／SEQUEL → skl。"""
    letters = re.sub(r"[^a-z]", "", word.lower())
    if not letters:
        return ""
    letters = letters.replace("ph", "f").replace("ck", "k").replace("q", "k").replace("c", "k").replace("x", "ks")
    skeleton = letters[0]
    for char in letters[1:]:
        if char in "aeiouyh":
            continue
        if char != skeleton[-1]:
            skeleton += char
    return skeleton


def _edit_distance(first: str, second: str) -> int:
    previous = list(range(len(second) + 1))
    for i, char_a in enumerate(first, 1):
        current = [i]
        for j, char_b in enumerate(second, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (char_a != char_b)))
        previous = current
    return previous[-1]


def _alnum(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text).casefold()


def _latin_units(text: str) -> list[tuple[str, int, int]]:
    """逐字稿中可能是英文詞的片段：單一單字、拆開的字母（S Q L）、相鄰兩個單字併起來。"""
    tokens = [(m.group(), m.start(), m.end()) for m in LATIN_TOKEN.finditer(text)]
    units = list(tokens)
    # 拆開的字母：連續 2～6 個單一字母，只隔一個空白或連字號
    index = 0
    while index < len(tokens):
        run_end = index
        while (
            run_end + 1 < len(tokens)
            and len(tokens[run_end][0]) == 1 and len(tokens[run_end + 1][0]) == 1
            and text[tokens[run_end][2]:tokens[run_end + 1][1]] in (" ", "-")
        ):
            run_end += 1
        if run_end > index:
            units.append(("".join(tok[0] for tok in tokens[index:run_end + 1]), tokens[index][1], tokens[run_end][2]))
        index = run_end + 1
    # 相鄰兩個單字（只隔一個空白）：My SEQUEL → MySEQUEL
    for first, second in zip(tokens, tokens[1:]):
        if text[first[2]:second[1]] == " ":
            units.append((first[0] + second[0], first[1], second[2]))
    return units


# ---------------------------------------------------------------------
# 詞彙索引與比對
# ---------------------------------------------------------------------

class TermIndex:
    """把知識庫詞條整理成可快速比對的索引。records 是 structured_knowledge 的記錄。"""

    def __init__(self, records, categories=None):
        categories = MATCH_CATEGORIES if categories is None else categories
        self.entries: list[dict] = []
        self.known_forms: set[str] = set()          # 任何詞條的正確寫法與別名（比對時不能把它們當誤聽）
        self.cjk_entries: list[tuple[int, str]] = []
        self.cjk_entry_by_position: dict[int, dict] = {}
        self.cjk_postings: dict = defaultdict(list)
        self.latin_entries: list[dict] = []
        self.alias_entries: list[tuple[str, dict]] = []
        for record in records or []:
            if not isinstance(record, dict) or record.get("status") != "active":
                continue
            if str(record.get("category", "")).strip() not in categories:
                continue
            term = str(record.get("term", "")).strip()
            if not term:
                continue
            entry = {
                "term": term,
                "category": str(record.get("category", "")).strip(),
                "record_id": str(record.get("id", "")),
                "definition": str(record.get("definition", "") or ""),
                "aliases": normalize_aliases(record.get("aliases"), term),
            }
            self.entries.append(entry)
            self.known_forms.add(term.casefold())
            for alias in entry["aliases"]:
                self.known_forms.add(alias.casefold())
                self.alias_entries.append((alias, entry))
        for entry in self.entries:
            term = entry["term"]
            if PURE_CJK.match(term):
                position = len(self.cjk_entries)
                self.cjk_entries.append((position, term))
                self.cjk_entry_by_position[position] = entry
                for offset, char in enumerate(term):
                    for syllable_class in _syllable_classes(char):
                        self.cjk_postings[syllable_class].append((position, offset))
            elif LATIN_TERM.match(term) and len(re.findall(r"[A-Za-z]", term)) >= 3:
                norm = _alnum(term)
                self.latin_entries.append({"entry": entry, "norm": norm, "skeleton": _skeleton(term)})

    def __bool__(self):
        return bool(self.entries)


def _find_cjk(text: str, index: TermIndex, threshold: float) -> list[dict]:
    if _pinyin is None or not index.cjk_entries:
        return []
    hits = []
    for run in CJK_RUN.finditer(text):
        run_text = run.group()
        run_length = len(run_text)
        votes: dict = defaultdict(int)
        for i, char in enumerate(run_text):
            seen = set()
            for syllable_class in _syllable_classes(char):
                for posting in index.cjk_postings.get(syllable_class, ()):
                    if posting in seen:
                        continue
                    seen.add(posting)
                    position, offset = posting
                    start = i - offset
                    if 0 <= start <= run_length - len(index.cjk_entries[position][1]):
                        votes[(position, start)] += 1
        for (position, start), vote_count in votes.items():
            term = index.cjk_entries[position][1]
            length = len(term)
            if vote_count < max(2, length - 1):
                continue
            window = run_text[start:start + length]
            if window == term or window.casefold() in index.known_forms:
                continue
            sims = [_char_similarity(a, b) for a, b in zip(window, term)]
            score = sum(sims) / length
            needed = 1.0 if length == 2 else threshold   # 兩個字的短詞：唸法必須完全相同
            if score >= needed and sum(1 for s in sims if s >= 0.85) >= max(2, length - 1) and sims.count(1.0) >= 1:
                hits.append({
                    "span": window, "term": term, "score": round(score, 2), "kind": "zh_sound",
                    "start": run.start() + start, "_entry": index.cjk_entry_by_position[position],
                })
    return hits


def _find_latin(text: str, index: TermIndex) -> list[dict]:
    if not index.latin_entries or not re.search(r"[A-Za-z]", text):
        return []
    hits = []
    for unit, start, end in _latin_units(text):
        unit_norm = _alnum(unit)
        if len(unit_norm) < 3 or unit.casefold() in index.known_forms:
            continue
        unit_skeleton = _skeleton(unit)
        for item in index.latin_entries:
            norm = item["norm"]
            if unit_norm == norm or unit_norm in (norm + "s", norm + "es") or norm in (unit_norm + "s", unit_norm + "es"):
                continue   # 完全相同，或只是單複數
            same_sound = len(item["skeleton"]) >= 3 and unit_skeleton == item["skeleton"]
            close_spelling = (
                len(norm) >= 5 and len(unit_norm) >= 5 and unit_norm[0] == norm[0]
                and _edit_distance(unit_norm, norm) <= (1 if min(len(norm), len(unit_norm)) < 8 else 2)
            )
            if same_sound or close_spelling:
                hits.append({
                    "span": text[start:end], "term": item["entry"]["term"], "score": 1.0 if same_sound else 0.9,
                    "kind": "en_sound", "start": start, "_entry": item["entry"],
                })
    return hits


def _find_aliases(text: str, index: TermIndex) -> list[dict]:
    hits = []
    folded = text.casefold()
    for alias, entry in index.alias_entries:
        needle = alias.casefold()
        if re.search(r"[A-Za-z0-9]", alias):
            pattern = r"(?<![A-Za-z0-9])" + re.escape(needle) + r"(?![A-Za-z0-9])"
        else:
            pattern = re.escape(needle)
        for match in re.finditer(pattern, folded):
            hits.append({
                "span": text[match.start():match.end()], "term": entry["term"], "score": 1.0, "kind": "alias",
                "start": match.start(), "_entry": entry,
            })
    return hits


def split_transcript_line(line: str) -> tuple[str, str]:
    """"[00:00:05 - 00:00:07] 文字" → ("00:00:05", "文字")；沒有時間戳就回 ("", 整行)。"""
    match = TIMESTAMP_LINE.match(line.strip())
    if match:
        return match.group(1), match.group(3)
    return "", line.strip()


def find_suspected_mishearings(transcript: str, index: TermIndex, threshold: float | None = None) -> list[dict]:
    """逐行比對逐字稿，回傳依出現順序排序的疑似誤聽。每筆：
    line（原始整行）、time（開始時間）、span（逐字稿裡的寫法）、term（知識庫詞彙）、
    category、record_id、kind（alias／zh_sound／en_sound）、score。"""
    if not index or not MISHEARING_MATCH_ENABLED:
        return []
    threshold = MISHEARING_MATCH_THRESHOLD if threshold is None else threshold
    results = []
    for line in (transcript or "").splitlines():
        if not line.strip():
            continue
        start_time, text = split_transcript_line(line)
        if not text:
            continue
        found = _find_aliases(text, index) + _find_cjk(text, index, threshold) + _find_latin(text, index)
        # 同一段文字只留分數最高的最多兩個詞（唸法完全相同的兩個詞都列出）；平手時固定依詞排序，結果才可重現
        by_span: dict = defaultdict(list)
        for hit in found:
            by_span[(hit["start"], hit["span"])].append(hit)
        for (position, span), candidates in sorted(by_span.items(), key=lambda item: item[0]):
            unique = {}
            for hit in candidates:
                key = hit["term"]
                if key not in unique or (hit["score"], hit["kind"] == "alias") > (unique[key]["score"], unique[key]["kind"] == "alias"):
                    unique[key] = hit
            ranked = sorted(unique.values(), key=lambda hit: (-hit["score"], hit["term"]))[:2]
            for hit in ranked:
                entry = hit.pop("_entry")
                results.append({
                    "line": line.strip(), "time": start_time, "span": hit["span"], "term": hit["term"],
                    "category": entry["category"], "record_id": entry["record_id"],
                    "kind": hit["kind"], "score": hit["score"],
                })
                if len(results) >= MAX_HITS:
                    return results
    return results


def match_single_text(text: str, index: TermIndex, threshold: float | None = None) -> list[dict]:
    """對一小段文字（例如一個知識庫候選詞）做同樣的比對。"""
    return find_suspected_mishearings(text, index, threshold)
