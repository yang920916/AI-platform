"""關鍵字檢索（混合檢索的詞彙那一半）。

向量檢索擅長語意，但型號、料號、人名、縮寫這類「一個字都不能差」的詞，
embedding 常常抓不準：問「PX200 保固幾年」，語意上接近的可能是別款產品的
保固條款，而真正含有 PX200 的那一段反而排不上來。這個模組在向量分數之外
另外算一個詞彙分數，讓這類詞命中時能被找到、並且排在前面。

做法刻意保持簡單、可解釋，沒有索引、沒有新的資料庫相依：
- 查詢切成「詞」：英數代碼（PX200、AB-1234、v2.1）、英文單字、以及中日文的
  雙字組（中文沒有空白，用相鄰兩字當詞）與 3～6 字的短語（人名、專有名詞）。
  虛詞與「是什麼」「是在幹嘛的」「請問」「有沒有」這類只是在發問的字眼是詞和詞之間的分隔，不會黏在名稱上
  （「管理部是什麼」要得到「管理部」，而不是「管理部是什麼」「部是」「是什」）。
- 候選 chunk 本來就已經因為向量計分被取回，詞彙分數直接對這批內容計算：
  以子字串次數算 tf、候選集合算 idf，做長度正規化的 BM25 變體。
- keyword_score 是 0～1 的「查詢中有資訊量的詞，被這段內容命中的比例」，
  所以可以直接拿來當門檻，也看得懂。
"""

import math
import re
import unicodedata
from dataclasses import dataclass
from types import SimpleNamespace

K1 = 1.2
B = 0.75
MAX_TERMS = 30

_ASCII_TOKEN = re.compile(r"[A-Za-z0-9]+(?:[._\-/][A-Za-z0-9]+)*")
_CJK_RUN = re.compile(r"[㐀-䶿一-鿿぀-ヿ]+")
_HAS_DIGIT = re.compile(r"\d")
_HAS_LETTER = re.compile(r"[A-Za-z]")

# 太常見、單獨出現沒有資訊量的詞（idf 本來就會把它們壓低，這裡再擋一次，
# 避免很小的知識庫裡 idf 估不準）
_ASCII_STOP = frozenset({
    "the", "and", "for", "with", "what", "how", "is", "are", "was", "to", "of", "in", "on", "a", "an", "do",
    "does", "can", "i", "you", "my", "me", "it", "this", "that", "or", "if", "be", "we", "your", "our", "at",
})
_CJK_STOP = frozenset({
    "請問", "如何", "什麼", "怎麼", "可以", "是否", "有沒", "沒有", "需要", "一下", "我要", "我想", "想要",
    "哪裡", "哪些", "多少", "為什", "什麼", "是不", "不是", "能不", "可不", "請教", "想問", "知道", "告訴",
})
# 只是在發問、沒有內容的片語（疑問詞、客套話）。
_QUESTION_PHRASES = frozenset({
    "是什麼意思", "是甚麼意思", "是什麼", "是甚麼", "是什么", "什麼是", "甚麼是", "什麼叫", "是誰", "是哪位", "是哪個",
    "是哪一個", "是在做什麼的", "是在做甚麼的", "是在幹嘛的", "是在干嘛的", "是做什麼的", "是做甚麼的", "是幹嘛的", "是干嘛的",
    "是在做什麼", "是在做甚麼", "是在幹嘛", "是在干嘛", "是做什麼", "是做甚麼", "是幹嘛", "是干嘛",
    "做什麼的", "做甚麼的", "幹嘛的", "干嘛的", "為什麼", "為甚麼", "為何", "怎麼樣", "怎樣", "哪個", "哪位",
    "請問一下", "請教一下", "想問一下", "想請問", "我想請問", "我想問", "我想知道", "請告訴我", "麻煩",
    # 「A 不 A」問句：只有 _CJK_STOP 裡的「有沒」「是不」會把「有沒有」「是不是」切剩一個落單的「有」「是」黏在後面。
    "有沒有", "是不是", "能不能", "可不可以", "可不可", "會不會", "要不要", "對不對", "好不好", "行不行", "有無",
})
# 把中日文片段從「虛詞」與上面這些「發問的字眼」切開，它們不是詞，是詞和詞之間的分隔：
#   * 虛詞：「PX200的保固期」才會得到「保固期」，而不是黏著「的」的假詞（那種詞在知識庫裡不存在，
#     只會把所有人的分數一起壓低）。
#   * 發問的字眼：「管理部是什麼」若不切開，得到的是「管理部是什麼、管理、理部、部是、是什」——真正要找的名稱
#     「管理部」不在裡面（黏著「是什麼」），而「部是」「是什」會誤中任何有「…是什麼…」的內容；
#     「請問出差報帳要附什麼」也會得到跨過字眼邊界的「問出」「附什」。
# 長的片語要排在前面，「什麼是」才不會先被短的「什麼」切掉。
_SPLITTERS = re.compile(
    "|".join(sorted((re.escape(word) for word in _CJK_STOP | _QUESTION_PHRASES), key=len, reverse=True)) + "|[的了嗎呢吧啊呀]"
)


@dataclass(frozen=True)
class QueryTerms:
    terms: tuple[str, ...]
    codes: frozenset[str]


def normalize(text: str | None) -> str:
    """全形半形、大小寫一致（NFKC＋小寫），「ＡＢ－１２３４」與「ab-1234」視為同一個詞。"""
    return unicodedata.normalize("NFKC", text or "").lower()


def _is_code_like(token: str) -> bool:
    """型號／料號／版本號這類必須完整命中的詞：同時含字母與數字（PX200）、
    含分隔符且有數字（12-34、v2.1）、純數字但夠長（1002345）、或全大寫縮寫
    （SKU、ISO）。純短數字（年份、「3 天」）當一般的詞。"""
    letters = bool(_HAS_LETTER.search(token))
    digits = bool(_HAS_DIGIT.search(token))
    separated = any(ch in token for ch in "._-/")
    if letters and digits:
        return True
    if separated and digits:
        return True
    if digits and not letters and len(token) >= 5:
        return True
    return letters and token.isupper() and len(token) >= 3


def extract_terms(query_text: str) -> QueryTerms:
    original = unicodedata.normalize("NFKC", query_text or "")
    terms: list[str] = []
    codes: set[str] = set()

    for token in _ASCII_TOKEN.findall(original):
        lowered = token.lower()
        if len(lowered) < 2 or lowered in _ASCII_STOP:
            continue
        terms.append(lowered)
        if _is_code_like(token):
            codes.add(lowered)

    segments = [
        segment
        for run in _CJK_RUN.findall(original)
        for segment in _SPLITTERS.split(run)
    ]
    for segment in segments:
        if len(segment) < 2:
            continue
        # 整段短語（人名、專有名詞）；長句只拆雙字組。發問的字眼已經在上面被切掉，不會出現在詞裡。
        if 3 <= len(segment) <= 6:
            terms.append(segment)
        for index in range(len(segment) - 1):
            terms.append(segment[index:index + 2])

    unique = list(dict.fromkeys(terms))[:MAX_TERMS]
    return QueryTerms(terms=tuple(unique), codes=frozenset(code for code in codes if code in unique))


def _searchable_text(row: SimpleNamespace) -> str:
    """關鍵字比對不只看 chunk 內文，也看文件標題與章節路徑。

    native 文件通常已把標題放在 content 第一行，但同步來源未必如此；只在標題／章節不在內文時補上，避免重複文字改變長度正規化。
    """
    content = str(getattr(row, "content", "") or "")
    parts = [content]
    known = normalize(content)
    metadata = getattr(row, "metadata", None)
    metadata = metadata if isinstance(metadata, dict) else {}
    candidates = [metadata.get("title"), metadata.get("term"), *(getattr(row, "heading_path", None) or [])]
    for value in candidates:
        if not isinstance(value, str) or not value.strip():
            continue
        cleaned = value.strip()
        normalized = normalize(cleaned)
        if normalized and normalized not in known:
            parts.append(cleaned)
            known += "\n" + normalized
    return normalize("\n".join(parts))


def annotate(
    scored: list[tuple[float, SimpleNamespace]], query_text: str, *,
    weight: float, exact_bonus: float, keyword_min: float, min_score: float | None,
) -> list[tuple[float, SimpleNamespace]]:
    """在每個 row 上補：
      keyword_score  0～1，查詢中（idf 加權後）被這段內容命中的比例
      exact_code     查詢裡所有代碼類詞都出現在這段內容（沒有代碼類詞則為 False）
      keyword_pass   是否能「靠關鍵字」通過門檻：exact_code 或 keyword_score ≥ keyword_min
      hybrid_score   排序用：cosine ＋ weight×keyword_score ＋（exact_code 的加成）
      match_type     semantic｜keyword｜both
    score 仍然是原本的 cosine——門檻與 top_score 的校準都以它為準，
    關鍵字只是額外的救援與加分，不改變 score 的意義。"""
    parsed = extract_terms(query_text)
    rows = [row for _score, row in scored]

    if not parsed.terms or not rows:
        for score, row in scored:
            row.keyword_score, row.exact_code, row.keyword_pass = 0.0, False, False
            row.hybrid_score, row.match_type = score, "semantic"
        return scored

    texts = [_searchable_text(row) for row in rows]
    lengths = [max(len(text), 1) for text in texts]
    average = sum(lengths) / len(lengths)
    total = len(rows)

    document_frequency = {term: sum(1 for text in texts if term in text) for term in parsed.terms}
    idf = {
        term: math.log(1 + (total - df + 0.5) / (df + 0.5)) for term, df in document_frequency.items()
    }
    weight_sum = sum(idf.values()) or 1.0

    for (score, row), text, length in zip(scored, texts, lengths):
        gained = 0.0
        for term in parsed.terms:
            tf = text.count(term)
            if tf == 0:
                continue
            saturation = tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / average))
            gained += idf[term] * min(1.0, saturation)
        keyword_score = min(1.0, gained / weight_sum)
        exact_code = bool(parsed.codes) and all(code in text for code in parsed.codes)
        keyword_pass = exact_code or keyword_score >= keyword_min

        vector_ok = min_score is None or score >= min_score
        if vector_ok:
            match_type = "both" if keyword_score > 0 else "semantic"
        else:
            match_type = "keyword"

        row.keyword_score = keyword_score
        row.exact_code = exact_code
        row.keyword_pass = keyword_pass
        row.hybrid_score = score + weight * keyword_score + (exact_bonus if exact_code else 0.0)
        row.match_type = match_type
    return scored
