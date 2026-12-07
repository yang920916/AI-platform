"""系統板的「企劃書進度」：讀每個系統的企劃書，看「分期／階段」那一節，每一期的狀態用**文件裡寫的標示**讀出來，不推測。

企劃書從哪裡來（同一個系統可以有很多份；每份都標示來源）：
  * 開發版（管理部 TODO 看板）上對得到這個系統的卡片——卡片內文（Markdown）或附件（.md／.txt／.docx／.pdf）——見 plan_cards.py；
    使用者會在開發版上更新企劃書，所以這是主要來源；
  * repo 裡登記的企劃書（system_registry.py 的 plans）。
  同一份企劃書（標題相同）在好幾個地方都有時，只算最新的那一份，其餘的註明「另有 N 份較舊的同名版本沒有計入」。

怎麼讀一份：
  * 找第一個二級標題（##）含「分期、開發階段、實施階段、階段建議、分階段導入」的章節；
  * 章節裡有三級標題（###）就一個標題是一個階段；沒有就讀表格，一列是一個階段（第一欄是名稱）；
  * 沒有 Markdown 標題的文字（Word、PDF 轉出來的）就找「第一階段、第二期、Phase 1」開頭的短行當階段；
  * 狀態只看**階段標題（或表格的狀態欄）裡括號寫的字**：
      已實作／已完成／已上線／已部署／已交付／✅ → 已完成；進行中／實作中／開發中／部分完成 → 進行中；
      未開始／尚未／未實作／未完成／規劃中／本期不做／不納入／暫不／視需要／後期 → 未開始；
    例如「### 第一階段：歷史紀錄（已實作）」。沒寫的就是「未標示」，**不算完成**——文件沒寫，系統板不猜
    （每個階段多一個 marked：是不是作者自己標的）。
  * 階段底下的待辦清單（`- [x]` 已勾、`- [ ]` 沒勾）也是作者寫的：沒有括號標示時，全勾＝已完成、勾了一部分＝進行中、都沒勾＝未開始；
    有清單的階段多一個 tasks（{done, total}），畫面會顯示「清單 3／5 項」，百分比也依清單的完成比例算。
  * 「視需要」「後續」開頭的列（選配或之後再說的項目）一律當作未開始。
百分比＝各階段的完成程度加總 ÷ 全部階段（畫面端算：已完成＝1、有清單的＝勾選比例、其餘＝0），整份都沒有作者標的狀態就算不出來。
這是依文件標示，不是品質或時程的判斷。
"""

import re
from datetime import datetime, timezone

from . import progress_git as git
from . import system_registry as registry

SECTION_NAMES = ("分期", "開發階段", "實施階段", "階段建議", "分階段導入")
HEADER_LINES = 14
TITLE_LIMIT = 80
STATUS_COLUMNS = ("狀態", "進度", "現況", "完成度")
_PAREN = re.compile(r"[（(]([^（()）]*)[）)]")
_TODO = re.compile(r"尚未|未開始|未實作|未完成|未做|規劃中|本期不|不納入|暫不|視需要|後期")
_DOING = re.compile(r"進行中|實作中|開發中|部分完成|施工中")
_DONE = re.compile(r"已實作|已完成|已上線|已部署|已交付|✅")
_OPTIONAL_TITLE = re.compile(r"^(視需要|後續|選配|未來)")
_VERSION = re.compile(r"\bV\d+(?:\.\d+)*")
_VERSION_LABEL = re.compile(r"版本[：:]\s*([^\s　]+)")
_DATE = re.compile(r"20\d\d-\d\d-\d\d")
_CHECKBOX = re.compile(r"^\s*[-*+]\s+\[([ xX])\]")
_NUMBERED_SUBSECTION = re.compile(r"^###\s+\d+\.\d+")
# 沒有 Markdown 標題的文字（Word、PDF）：「第一階段：…」「第二期 …」「階段 3」「Phase 2b：…」開頭的短行就是一個階段。
_PLAIN_PHASE = re.compile(r"^(第\s*[一二三四五六七八九十百零〇0-9]+\s*[階期]\s*段?|階段\s*[0-9一二三四五六七八九十]+|Phase\s*[0-9]+[a-z]?)(?![一-龥A-Za-z0-9])", re.IGNORECASE)
PLAIN_PHASE_LIMIT = 90


def status_of(text: str) -> str | None:
    """一段文字（括號裡的標示、表格的狀態欄）代表什麼狀態；沒有任何標示用語回 None。否定的說法優先（「尚未完成」不是已完成）。"""
    if _TODO.search(text):
        return "todo"
    if _DOING.search(text):
        return "doing"
    if _DONE.search(text):
        return "done"
    return None


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= TITLE_LIMIT else text[: TITLE_LIMIT - 1] + "…"


def _split_title(heading: str) -> tuple[str, str, str, bool]:
    """標題 → (名稱, 狀態, 標示原文, 是不是作者自己標的)。狀態只從括號裡找；括號裡不是狀態的（例如「V0.5 新增」）原樣留在名稱裡。
    「視需要」「後續」開頭的列是程式當作未開始（不是作者標的，marked 是 False），不會讓整份企劃書變成「有標示」。"""
    status, note, marked = "unmarked", "", False
    title = heading
    for group in _PAREN.finditer(heading):
        found = status_of(group.group(1))
        if found:
            status, note, marked = found, group.group(1).strip(), True
            title = (heading[: group.start()] + heading[group.end():]).strip()
            break
    if _OPTIONAL_TITLE.match(title) and status == "unmarked":
        status = "todo"
    return _clip(title.strip("：: ")), status, note, marked


def _plain(text: str) -> str:
    return re.sub(r"[*`]|\[([^\]]+)\]\([^)]*\)", lambda m: m.group(1) or "", text).strip()


def _lines_without_code(text: str) -> list[str]:
    lines, fenced = [], False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            lines.append(line)
    return lines


def _section(lines: list[str]) -> list[str]:
    """第一個符合的 ## 章節的內容（不含標題本身）；沒有就空清單。"""
    start = None
    for index, line in enumerate(lines):
        if re.match(r"^#{1,2}\s", line) and not line.startswith("###"):
            if start is not None:
                return lines[start:index]
            if line.startswith("## ") and any(name in line for name in SECTION_NAMES):
                start = index + 1
    return lines[start:] if start is not None else []


def _cells(line: str) -> list[str]:
    inner = line.strip().strip("|")
    return [_plain(cell) for cell in re.split(r"(?<!\\)\|", inner)]


def _table_phases(lines: list[str]) -> list[dict]:
    rows = [line for line in lines if line.strip().startswith("|")]
    if len(rows) < 3 or not re.match(r"^\|?\s*:?-{2,}", rows[1].strip().lstrip("|").strip()):
        return []
    header = _cells(rows[0])
    status_column = next((index for index, name in enumerate(header) if name in STATUS_COLUMNS), None)
    phases = []
    for row in rows[2:]:
        cells = _cells(row)
        if not cells or not cells[0]:
            continue
        title, status, note, marked = _split_title(cells[0])
        if len(title) <= 8 and len(cells) > 1 and cells[1] and status_column != 1 and not re.search(r"[：:]", title):
            title = _clip(f"{title}：{cells[1]}")  # 只有「第一期」這種短名稱時，帶上內容的開頭才看得懂是什麼
        if status_column is not None and status_column < len(cells) and cells[status_column]:
            cell_status = status_of(cells[status_column])
            if cell_status:
                status, note, marked = cell_status, cells[status_column], True
        phases.append({"title": title, "status": status, "note": note, "marked": marked})
    return phases


def _with_tasks(phase: dict, body: list[str]) -> dict:
    """階段底下的待辦清單：有的話記下 tasks；沒有括號標示時，用清單決定狀態（全勾＝完成、勾一部分＝進行中、都沒勾＝未開始）。"""
    boxes = [match.group(1) for match in map(_CHECKBOX.match, body) if match]
    if boxes:
        done = sum(1 for box in boxes if box != " ")
        phase["tasks"] = {"done": done, "total": len(boxes)}
        if not phase["marked"]:
            phase["status"] = "done" if done == len(boxes) else ("doing" if done else "todo")
            phase["marked"] = True
    return phase


def _heading_phases(lines: list[str]) -> list[dict]:
    result, current = [], None
    for line in lines:
        if line.startswith("### "):
            if _NUMBERED_SUBSECTION.match(line):  # 「9.1 旗標狀態機」這種帶章節編號的小節是說明，不是階段
                current = None
                continue
            title, status, note, marked = _split_title(_plain(line[4:].strip()))
            current = {"phase": {"title": title, "status": status, "note": note, "marked": marked}, "body": []}
            result.append(current)
        elif current is not None:
            current["body"].append(line)
    return [_with_tasks(item["phase"], item["body"]) for item in result]


def _plain_text_phases(text: str) -> list[dict]:
    """Word／PDF 轉出來的純文字：階段開頭的短行。同一個階段名稱出現兩次（目錄與內文）就用後面那次。"""
    found: dict[str, dict] = {}
    for raw in _lines_without_code(text):
        line = raw.strip()
        match = _PLAIN_PHASE.match(line)
        if not match or len(line) > PLAIN_PHASE_LIMIT or line.endswith(("。", "，", "；")):
            continue
        title, status, note, marked = _split_title(_plain(line))
        found[re.sub(r"\s+", "", match.group(1)).casefold()] = {"title": title, "status": status, "note": note, "marked": marked}
    return list(found.values())


def phases_of(text: str) -> list[dict]:
    lines = _section(_lines_without_code(text))
    found = _heading_phases(lines) or _table_phases(lines)
    return found or _plain_text_phases(text)


def parse(text: str, path: str, fallback_date: str | None = None, fallback_title: str | None = None, source: dict | None = None) -> dict:
    """一份企劃書 → {path, title, version, updated, phases, source}。版本與日期從開頭幾行找，日期找不到就用 fallback_date（檔案或卡片最後更新的時間）；
    標題沒有（Word、PDF 轉出來的文字）就用 fallback_title（附件檔名、卡片標題），再沒有就用檔名。source 說明這份是從哪裡讀來的。"""
    head = _lines_without_code(text)[:HEADER_LINES]
    title = next((line[2:].strip() for line in head if line.startswith("# ")), fallback_title or path.rsplit("/", 1)[-1].removesuffix(".md"))
    joined = "\n".join(head)
    labelled = _VERSION_LABEL.search(joined)
    version = (_VERSION.match(labelled.group(1)) if labelled else None) or _VERSION.search(joined)
    date = _DATE.search(joined)
    from . import plan_numbering  # 在函式裡才 import：plan_numbering 本身要用這個檔案的函式

    numbered = plan_numbering.parse_numbered(text)  # 簡稱與 V#-S#-## 編號（系統板拿它跟卡片上的代辦事項對；送給畫面之前由 system_store 拿掉）
    return {
        "path": path, "title": _plain(title), "version": version.group(0) if version else (labelled.group(1) if labelled else ""),
        "updated": date.group(0) if date else (fallback_date[:10] if fallback_date else None), "phases": phases_of(text),
        "source": source or {"kind": "repo", "label": path, "at": fallback_date}, "shortname": numbered.shortname, "numbered": numbered,
    }


def _key(title: str) -> str:
    return re.sub(r"\s+", "", title).casefold()


def stamp_of(document: dict) -> datetime:
    """這份文件「有多新」：來源的更新時間（附件上傳、卡片更新、Git 檔案日期），沒有就用文件開頭寫的日期。
    一律轉成有時區的時間再比（Git 的日期帶 +08:00、資料庫的是 UTC：直接比字串會比錯）；讀不出來就算最舊。"""
    raw = (document.get("source") or {}).get("at") or document.get("updated") or ""
    try:
        moment = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def combine(documents: list[dict]) -> list[dict]:
    """同標題、同簡稱的企劃書只留最新的一份，其餘算在 older 裡。沒有簡稱的文件仍用標題比對。"""
    def identity(document: dict) -> tuple[str, str]:
        return _key(document["title"]), document.get("shortname") or ""

    best: dict[tuple[str, str], dict] = {}
    older: dict[tuple[str, str], int] = {}
    for document in documents:
        key = identity(document)
        if key in best:
            older[key] = older.get(key, 0) + 1
            if stamp_of(document) < stamp_of(best[key]):
                continue
        best[key] = document
    result = []
    for document in documents:
        key = identity(document)
        if best.get(key) is document:
            result.append({**document, "older": older.get(key, 0)})
    return result


def build(client_id: str, extra_documents: list[dict] | None = None, skipped: list[dict] | None = None) -> dict:
    """這個系統的企劃書進度：{documents, skipped, warnings, readAt}。documents 是 repo 裡登記的企劃書加上 extra_documents（開發版卡片上的，
    見 plan_cards.py），同標題與簡稱只留最新的；skipped 是讀不了的附件（檔名與原因）；Git 讀不到只影響 repo 那一部分，寫進 warnings，
    而且整份清單是空的時候才多一個 error（畫面才不會把「讀不到」當成「沒有企劃書」）。"""
    documents, warnings = [], []
    paths = registry.entry(client_id).get("plans") or []
    if paths:
        if git.head() is None:
            warnings.append(f"repo 裡的企劃書讀不到：{git.last_error or '讀不到 Git 紀錄'}")
        else:
            for path in paths:
                text = git.read_file(path)
                if text is not None:
                    documents.append(parse(text, path, git.file_date(path)))
    documents += extra_documents or []
    combined = combine(documents)
    result = {"documents": combined, "skipped": skipped or [], "warnings": warnings, "readAt": datetime.now(timezone.utc).isoformat()}
    if warnings and not combined:
        result["error"] = warnings[0]
    return result
