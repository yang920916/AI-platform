"""依標題結構把長文件切成可檢索的 chunk（長文件地基 步驟 1-2）。

純函式、沒有任何 I/O：同樣的輸入永遠產生同樣的輸出，所以 snapshot 的
manifest hash（含 chunking_strategy／chunking_version）就足以代表「這批
chunk 長什麼樣」，RESUME 時也不需要重新切塊。

兩條不能破壞的規則：
1. strategy="none"，或正文不超過 target_chars 時，維持**單一 chunk 且內容跟
   document.content 完全相同**——既有文件的 content_sha256 不變，embedding
   快取全部命中，切換到新策略不會讓舊資料重新算向量。
2. 真的要切多段時，每段內容開頭帶「【文件標題 › 章節 › 小節】」前綴再算向量，
   這樣「第 3 條 例外情形」這種單看內文語意不完整的段落，向量裡仍然帶得到
   它屬於哪份文件的哪一節。
"""

import re
from dataclasses import dataclass

STRATEGY_NONE = "none"
STRATEGY_HEADING_V1 = "heading-v1"

# Markdown 標題（# ～ ######）
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
# 中文章節：「一、總則」→ level 1；「（一）適用範圍」→ level 2
_CN_SECTION = re.compile(r"^([一二三四五六七八九十百]+)[、.．]\s*(\S.*)$")
_CN_PAREN = re.compile(r"^[（(]([一二三四五六七八九十]+)[）)]\s*(\S.*)$")
# 法規／規章的「第一章 總則」→ level 1、「第一節 適用範圍」→ level 2（「第一條」是
# 條文本身，不當標題）
_CN_CHAPTER = re.compile(r"^第\s*[一二三四五六七八九十百零〇\d]+\s*([章篇編節])")
# 數字編號：「1. 目的」→ level 1；「2.3 例外」→ level 2；「4.1.2 …」→ level 3
_NUM_SECTION = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,4})[、.．\s]\s*(\S.*)$")

# 編號型標題必須短、且不以句讀結尾，才不會把「3.5 公斤的設備很重。」誤判成標題
_MAX_HEADING_CHARS = 40
_SENTENCE_END = "。！？；，、,.;:!?"
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？；!?;])")


@dataclass(frozen=True)
class ChunkDraft:
    index: int
    content: str
    heading_path: tuple[str, ...]


def _heading_level(line: str) -> tuple[int, str] | None:
    """回傳 (層級, 標題文字)；不是標題回傳 None。"""
    stripped = line.strip()
    if not stripped:
        return None

    match = _MD_HEADING.match(stripped)
    if match:
        return len(match.group(1)), match.group(2).strip()

    if len(stripped) > _MAX_HEADING_CHARS or stripped[-1] in _SENTENCE_END:
        return None

    chapter = _CN_CHAPTER.match(stripped)
    if chapter:
        return (2 if chapter.group(1) == "節" else 1), stripped
    if _CN_SECTION.match(stripped):
        return 1, stripped
    if _CN_PAREN.match(stripped):
        return 2, stripped
    match = _NUM_SECTION.match(stripped)
    if match:
        return match.group(1).count(".") + 1, stripped
    return None


def _parse_sections(body: str) -> list[tuple[tuple[str, ...], str]]:
    """把正文拆成 [(標題路徑, 該節文字)]；第一個標題之前的文字路徑為空。"""
    sections: list[tuple[tuple[str, ...], str]] = []
    stack: list[tuple[int, str]] = []
    buffer: list[str] = []

    def flush() -> None:
        text = "\n".join(buffer).strip()
        buffer.clear()
        if text:
            sections.append((tuple(name for _level, name in stack), text))

    for line in body.splitlines():
        heading = _heading_level(line)
        if heading is None:
            buffer.append(line)
            continue
        flush()
        level, name = heading
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, name))
    flush()
    return sections


def _split_long_paragraph(paragraph: str, max_chars: int) -> list[str]:
    """單一段落超過 max_chars：先依換行、再依句號類標點切，仍超長才硬切。"""
    pieces: list[str] = []
    for line in paragraph.split("\n"):
        line = line.strip()
        if not line:
            continue
        sentences = [s for s in _SENTENCE_SPLIT.split(line) if s]
        current = ""
        for sentence in sentences:
            if len(sentence) > max_chars:
                if current:
                    pieces.append(current)
                    current = ""
                pieces.extend(sentence[i:i + max_chars] for i in range(0, len(sentence), max_chars))
            elif len(current) + len(sentence) <= max_chars:
                current += sentence
            else:
                pieces.append(current)
                current = sentence
        if current:
            pieces.append(current)
    return pieces


def _pack_section(text: str, target_chars: int, max_chars: int, min_chars: int) -> list[str]:
    units: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= max_chars:
            units.append(paragraph)
        else:
            units.extend(_split_long_paragraph(paragraph, max_chars))

    chunks: list[str] = []
    current = ""
    for unit in units:
        if not current:
            current = unit
        elif len(current) + 1 + len(unit) <= target_chars:
            current = f"{current}\n{unit}"
        else:
            chunks.append(current)
            current = unit
    if current:
        chunks.append(current)

    # 節內最後一塊太短就併回前一塊，避免產生只有一兩句話的 chunk
    if len(chunks) >= 2 and len(chunks[-1]) < min_chars and len(chunks[-2]) + 1 + len(chunks[-1]) <= max_chars:
        tail = chunks.pop()
        chunks[-1] = f"{chunks[-1]}\n{tail}"
    return chunks


def _compose(path: tuple[str, ...], text: str) -> str:
    if not path:
        return text
    return f"【{' › '.join(path)}】\n{text}"


def plan_chunks(
    content: str,
    *,
    strategy: str,
    title: str | None = None,
    target_chars: int = 600,
    max_chars: int = 900,
    min_chars: int = 80,
) -> list[ChunkDraft]:
    """決定一份文件要存成哪些 chunk。title 只用來當標題路徑的第一層（native
    文件的 content 是「標題\\n正文」，標題存在 metadata.title）。"""
    title = (title or "").strip() or None

    if strategy == STRATEGY_NONE:
        return [ChunkDraft(0, content, ())]

    base_path: tuple[str, ...] = (title,) if title else ()
    if len(content) <= target_chars:
        return [ChunkDraft(0, content, base_path)]

    body = content
    if title and content.startswith(title + "\n"):
        body = content[len(title) + 1:]

    drafts: list[ChunkDraft] = []
    for heading_path, text in _parse_sections(body):
        path = heading_path
        if title and not (path and path[0] == title):
            path = base_path + path
        for piece in _pack_section(text, target_chars, max_chars, min_chars):
            drafts.append(ChunkDraft(len(drafts), _compose(path, piece), path))

    if not drafts:
        return [ChunkDraft(0, content, base_path)]
    return drafts
