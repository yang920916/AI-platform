"""知識庫校正的「決定」層：哪些疑似誤聽可以直接修正、哪些只是建議。

原則是「完全確定才改」：
- 確定：使用者已經在知識庫詞條登錄過的常見誤聽（別名），逐字稿裡整詞出現。
  程式在整理逐字稿之前直接換成正確寫法，不交給 AI 臨場判斷；結果頁只列出這些改了什麼。
- 建議：其他所有比對結果（唸法相近、語意不明、辨識信心低）。不動原文，只當提示交給
  整理逐字稿的 AI 留意（AI 不得改寫）。

模組只做字串處理，不呼叫 LLM、不碰檔案，單元測試可以單獨載入。"""

try:  # 在 app 套件裡執行
    from .cleaning_assist import line_key, line_text, replace_span
except ImportError:  # 單元測試直接以檔案載入
    from cleaning_assist import line_key, line_text, replace_span

CERTAIN_KINDS = {"alias"}
CERTAIN_MIN_SPAN = 2        # 太短的別名（單一個字）太容易誤傷，一律只當建議


def known_terms(records) -> set[str]:
    """知識庫裡所有詞條的名稱（不分大小寫）。別名剛好也是另一個詞條名稱時，兩者會混淆，不算確定。"""
    return {str(record.get("term", "")).strip().casefold() for record in records or [] if isinstance(record, dict)}


def classify_hits(hits: list[dict], records=None) -> list[dict]:
    """替每一筆比對結果標上 tier：certain／suggested（回傳新的清單，不改動原本的）。"""
    terms = known_terms(records)
    terms_by_span: dict[tuple, set] = {}
    for hit in hits:
        terms_by_span.setdefault((hit["line"], hit["span"]), set()).add(hit["term"])
    classified = []
    for hit in hits:
        span = hit["span"]
        certain = (
            hit.get("kind") in CERTAIN_KINDS
            and len(span) >= CERTAIN_MIN_SPAN
            and span.casefold() != hit["term"].casefold()
            and span.casefold() not in terms
            and len(terms_by_span[(hit["line"], span)]) == 1      # 同一段字對到兩個詞：無法確定是哪一個
        )
        classified.append({**hit, "tier": "certain" if certain else "suggested"})
    return classified


def apply_certain_to_transcript(raw_transcript: str, hits: list[dict]) -> str:
    """把「確定」的誤聽換成知識庫的寫法。原始逐字稿檔案不變，只是交給整理的內容先換好。"""
    by_line: dict[str, list[tuple[str, str]]] = {}
    for hit in hits:
        if hit.get("tier") == "certain":
            by_line.setdefault(hit["line"], []).append((hit["span"], hit["term"]))
    if not by_line:
        return raw_transcript
    lines = []
    for line in str(raw_transcript or "").split("\n"):
        pairs = by_line.get(line.strip())
        key = line_key(line)
        if pairs and key:
            text = line_text(line)
            for span, term in pairs:
                text = replace_span(text, span, term)
            line = f"{key} {text}"
        lines.append(line)
    return "\n".join(lines)


def attach_chunk_lines(hits: list[dict], raw_transcript: str, new_transcript: str) -> list[dict]:
    """確定的修正會讓整理時看到的句子跟原始逐字稿不同。同一句裡的建議要記住「整理時看到的句子」
    （chunk_line），提示才對得上那一句；原本的 line 維持原始逐字稿的句子，結果頁顯示用。"""
    raw_lines, new_lines = str(raw_transcript or "").split("\n"), str(new_transcript or "").split("\n")
    if len(raw_lines) != len(new_lines):
        return list(hits)
    changed = {raw.strip(): new.strip() for raw, new in zip(raw_lines, new_lines) if raw.strip() != new.strip()}
    return [{**hit, "chunk_line": changed[hit["line"]]} if hit["line"] in changed else hit for hit in hits]
