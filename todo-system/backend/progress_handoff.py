"""系統板的進度來源之一：docs/HANDOFF.md 的「目前進度」——各系統做到哪、哪些推送了還沒部署、哪些還沒做。

HANDOFF.md 是人寫的交接文件，每個系統一個 `### 系統名` 小節，裡面是 `| 項目 | 狀態 |` 的表格（有些系統只有幾行文字）。
這裡把它讀成「每個系統一串 {項目, 狀態}」，原文原樣保留（畫面可以展開看全文）；另外用很保守的關鍵字標出「待部署」的項目
（待重建、待部署、尚未部署、尚未提交…）：只是提醒、附上原句，不是判斷——文件沒寫的，系統板不會自己推測。
"""

import re

PATH = "docs/HANDOFF.md"
_SECTION = re.compile(r"^##\s+3\.")
_NEXT_SECTION = re.compile(r"^##\s+\S")
_SUBSECTION = re.compile(r"^###\s+(.+?)\s*$")
_SEPARATOR = re.compile(r"^\|?\s*:?-{2,}")
# 推送了還沒上線、或還沒送出去的說法（「不需要重建」這類否定不算）。
_PENDING = re.compile(r"(?<![不無沒免])(?<!不需)(?<!無需)(待重建|待部署|尚未部署|還沒部署|未部署|待推送|尚未推送|尚未提交|未提交|需?要重建|需?要重新部署)")
_MARKUP = re.compile(r"[*`]|\[([^\]]+)\]\([^)]*\)")


def plain(text: str) -> str:
    return _MARKUP.sub(lambda m: m.group(1) or "", text).strip()


def summary_of(status: str, limit: int = 110) -> str:
    """一行摘要：去掉 Markdown 記號，取第一個句子（句號或分號前），太長就截斷。"""
    text = plain(status)
    first = re.split(r"[。；;]", text, maxsplit=1)[0].strip() or text
    return first if len(first) <= limit else first[: limit - 1] + "…"


def _cells(line: str) -> list[str]:
    inner = line.strip().strip("|")
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", inner)]


def parse(text: str) -> dict[str, list[dict]]:
    """小節名稱（`###` 後面第一個詞，例如 central-iam、mk-dashboard-system）→ 項目清單 [{title, status, pending, evidence}]。"""
    sections: dict[str, list[dict]] = {}
    inside = False
    key = None
    prose: list[str] = []

    def flush_prose():
        if key and prose:
            body = " ".join(prose).strip()
            if body:
                sections[key].append(_item("說明", body))
        prose.clear()

    for line in text.splitlines():
        if _SECTION.match(line):
            inside = True
            continue
        if inside and _NEXT_SECTION.match(line) and not line.startswith("###"):
            flush_prose()
            break
        if not inside:
            continue
        match = _SUBSECTION.match(line)
        if match:
            flush_prose()
            key = re.split(r"[\s（(]", match.group(1), maxsplit=1)[0]
            sections.setdefault(key, [])
            continue
        if key is None:
            continue
        stripped = line.strip()
        if stripped.startswith("|"):
            cells = _cells(stripped)
            if len(cells) >= 2 and not _SEPARATOR.match(stripped) and cells[0] not in ("項目",):
                sections[key].append(_item(plain(cells[0]), " | ".join(cells[1:])))
        elif stripped:
            prose.append(stripped)
    flush_prose()
    return sections


_CLAUSE_BREAK = "。；;\n"
EVIDENCE_LIMIT = 120


def _clause(status: str, found: re.Match) -> str:
    """提到「待部署」那一句（以句號、分號、換行為界），太長就留下前後各一段。畫面上「還沒完成」就是拿這一句給人看。"""
    start = max((status.rfind(mark, 0, found.start()) for mark in _CLAUSE_BREAK), default=-1) + 1
    ends = [status.find(mark, found.end()) for mark in _CLAUSE_BREAK]
    end = min((e for e in ends if e != -1), default=len(status))
    text = plain(status[start:end]).strip()
    if len(text) <= EVIDENCE_LIMIT:
        return text
    at = max(0, text.find(plain(found.group(0))))
    left = max(0, at - 40)
    return ("…" if left else "") + text[left: left + EVIDENCE_LIMIT].strip() + "…"


def _item(title: str, status: str) -> dict:
    found = _PENDING.search(status)
    evidence = _clause(status, found) if found else ""
    return {"title": title, "status": status, "summary": summary_of(status), "pending": bool(found), "evidence": evidence}
