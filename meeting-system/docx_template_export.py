"""把會議分析結果填進公司的「會議紀錄範本」.docx，會議結束後讓使用者直接下載。

跟 docx_export.py 的差別：docx_export 是用 python-docx 從零組出一份新文件，
沒有公司信頭、表格框線這些格式；這裡是打開範本檔本身（templates/
meeting_minutes_template.docx），只把該填的欄位換掉——信頭圖片、頁面設定、
字型、表格框線、編號清單樣式全部沿用範本，之後公司換範本只要換檔案，不用改
程式（章節標題與表格欄位名稱要維持不變，見 _locate_template_parts）。

這份是使用者下載的最終會議紀錄，內容要跟結果頁上的「會議紀錄」
（meeting_minutes.md）一致，所以以它為主要來源：會議摘要、主要討論事項、
已確認事項放進「二、討論過程摘要」，決議事項放進「三、決議事項」。
topic_clusters.json（cluster_obj）是補充：議題名稱填「一、討論議題」表，
結構化的待辦（負責人、期限分開存）填「四、待追蹤事項」表；cluster 沒有
內容（例如 JSON 解析失敗）時，議題與待辦也改從會議紀錄取。舊的分析結果
沒有 meeting_minutes.md 時，退回只用 cluster 的已確認事項／決議／待辦。
AI 推論（合理推論事項）、待確認事項、疑似辨識錯誤、後續建議不放進這份
正式格式——跟 docx_export.split_minutes_markdown() 的取捨一致，這些另外
由「AI議題」那份 Word 提供。

會議地點、主席是使用者上傳音檔時選填的欄位，有填才帶入；會議時間與與會人員
逐字稿沒有、系統也沒有輸入欄位，保持範本原樣，讓使用者下載後自己補。
"""

import copy
import io
import json
import os
import re
from datetime import datetime

from docx import Document
from docx.oxml import OxmlElement
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import _Row

DEFAULT_TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "templates", "meeting_minutes_template.docx"
)
# 預設用專案內附的範本；要在不重建映像檔的情況下換成別份範本，把檔案掛進
# 容器並用這個環境變數指到新路徑即可。
TEMPLATE_PATH = os.getenv("MINUTES_TEMPLATE_PATH", "").strip() or DEFAULT_TEMPLATE_PATH

# render_action_items_markdown() 在「沒有任何待辦」時會產生一列只有這些
# 佔位文字的資料，放進正式格式只會變成一列沒有資訊的「待確認」，視為沒有待辦。
_PLACEHOLDER_ITEMS = {"", "待確認", "無"}
_PLACEHOLDER_DEADLINES = {"", "未依逐字稿提及"}

_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"

_HEADING_ISSUES = "一、討論議題"
_HEADING_SUMMARY = "二、討論過程摘要"
_HEADING_DECISIONS = "三、決議事項"
_HEADING_ACTIONS = "四、待追蹤事項"

_ISSUE_HEADERS = ["編號", "議題內容", "提出單位/人員"]
_ACTION_HEADERS = ["編號", "事項說明", "負責單位", "下次檢討日期"]


def load_cluster_obj(results_dir: str) -> dict:
    """讀 results_dir 底下的 topic_clusters.json；沒有或壞掉都回傳空 dict，
    讓呼叫端自己決定要不要當成 404。"""
    path = os.path.join(results_dir or "", "topic_clusters.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _as_list(value) -> list:
    if not value:
        return []
    return value if isinstance(value, list) else [value]


def _item_text(item) -> str:
    """cluster 裡的項目大多是字串，但提示詞沒有硬性規定，模型偶爾會給
    dict；比照 transcript_cleaning.render_list() 把有值的欄位串起來，
    不能因為型別不是字串就讓內容消失或整份匯出失敗。"""
    if isinstance(item, dict):
        return "；".join(f"{key}: {value}" for key, value in item.items() if value not in (None, "", []))
    return str(item).strip() if item is not None else ""


def extract_minutes_content(cluster_obj: dict) -> dict:
    """把 cluster_obj 整理成範本要填的四塊內容（純函式，不碰 Word，方便單獨測試）：
    topics（議題名稱＋已確認事項）、decisions（決議，跨議題合併）、
    action_rows（待追蹤事項，每列 [事項說明, 負責單位, 下次檢討日期]）。"""
    topics: list[dict] = []
    decisions: list[str] = []
    action_rows: list[list[str]] = []
    for topic in _as_list((cluster_obj or {}).get("core_topics")):
        if not isinstance(topic, dict):
            continue
        facts = [_item_text(f) for f in _as_list(topic.get("confirmed_facts", topic.get("facts")))]
        topics.append({
            "name": _item_text(topic.get("topic")) or "未命名議題",
            "facts": [fact for fact in facts if fact],
        })
        decisions.extend(text for text in (_item_text(d) for d in _as_list(topic.get("decisions"))) if text)
        for action in _as_list(topic.get("action_items")):
            row = _action_row(action)
            if row:
                action_rows.append(row)
    return {"topics": topics, "decisions": decisions, "action_rows": action_rows}


def _action_row(action) -> list[str] | None:
    if not isinstance(action, dict):
        text = _item_text(action)
        return [text, "待確認", ""] if text not in _PLACEHOLDER_ITEMS else None
    item = _item_text(action.get("item"))
    if item in _PLACEHOLDER_ITEMS:
        return None
    # 範本沒有接洽對象／相關單位／備註欄，但這些是真實資訊（提示詞規定外部
    # 單位放在這裡，不能當負責人），併進事項說明，不丟掉。
    extras = []
    if _item_text(action.get("contact_target")):
        extras.append(f"接洽對象：{_item_text(action.get('contact_target'))}")
    units = action.get("related_units")
    units_text = "、".join(_item_text(u) for u in units) if isinstance(units, list) else _item_text(units)
    if units_text:
        extras.append(f"相關單位：{units_text}")
    if _item_text(action.get("notes")):
        extras.append(_item_text(action.get("notes")))
    description = item + (f"\n備註：{'；'.join(extras)}" if extras else "")
    owner = _item_text(action.get("owner")) or "待確認"
    deadline = _item_text(action.get("deadline"))
    return [description, owner, "" if deadline in _PLACEHOLDER_DEADLINES else deadline]


# ── 會議紀錄 Markdown（meeting_minutes.md）──────────────────────────
# 對應 DEFAULT_FINAL_FROM_CLUSTERS_PROMPT 的輸出格式（二級標題固定）。

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_MD_LIST_RE = re.compile(r"^(\s*)(?:[-*+]|\d+[.)、])\s+(.*)$")
_MD_TABLE_SEPARATOR_RE = re.compile(r"^\|?[\s:|-]+\|?$")
# 「無明確決議事項。」「本次會議沒有待確認事項」這類模型在沒有內容時寫的
# 佔位句；中間不允許標點，避免把「沒有反對意見，通過決議」這種真內容濾掉。
_MD_PLACEHOLDER_RE = re.compile(
    r"^(本次(會議)?)?(無|尚無|沒有|並無|目前無)(明確|具體|任何)?的?[^，,。；;：:]{0,8}(事項|決議|內容)[。.]?$"
)
_MD_PLACEHOLDER_ENTRIES = {"無", "無。", "（無）", "(無)", "逐字稿未提及", "逐字稿未提及。", "未依逐字稿提及", "待確認"}
_SUMMARY_SECTIONS = ("會議摘要", "主要討論事項", "已確認事項")


def _clean_inline(text: str) -> str:
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", str(text or ""))
    return re.sub(r"<br\s*/?>", "\n", text.replace("`", ""), flags=re.IGNORECASE).strip()


def _is_placeholder_entry(text: str) -> bool:
    text = text.strip()
    return not text or text in _MD_PLACEHOLDER_ENTRIES or bool(_MD_PLACEHOLDER_RE.match(text))


def parse_minutes_sections(minutes_markdown: str) -> dict[str, list[str]]:
    """依二級標題（## 會議摘要…）切成 {標題: 該段的原始行}。"""
    sections: dict[str, list[str]] = {}
    current = None
    for raw_line in (minutes_markdown or "").splitlines():
        heading = _MD_HEADING_RE.match(raw_line.strip())
        if heading and len(heading.group(1)) == 2:
            current = _clean_inline(heading.group(2))
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(raw_line.rstrip())
    return sections


def _section_entries(lines: list[str]) -> list[str]:
    """一段 Markdown 轉成條目清單：每個第一層列點／段落是一條；縮排的子列點
    併進上一條（段內換行）；用 ### 小標分組時，小標底下的內容都併進那個小標。
    表格不在這裡處理（待辦表格見 _minutes_action_rows），佔位句濾掉。"""
    entries: list[str] = []
    grouped = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("|"):
            continue
        heading = _MD_HEADING_RE.match(stripped)
        if heading:
            entries.append(_clean_inline(heading.group(2)))
            grouped = True
            continue
        item = _MD_LIST_RE.match(line)
        indent = len(item.group(1).expandtabs(4)) if item else 0
        text = _clean_inline(item.group(2) if item else stripped)
        if not text:
            continue
        if entries and (grouped or indent >= 2):
            entries[-1] += "\n" + text
        else:
            entries.append(text)
    return [entry for entry in entries if not _is_placeholder_entry(entry)]


def _minutes_action_rows(lines: list[str]) -> list[list[str]]:
    """會議紀錄裡的「待辦事項」表格（項目｜負責人｜期限｜備註）轉成待追蹤表的列。"""
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in lines
        if line.strip().startswith("|") and not _MD_TABLE_SEPARATOR_RE.match(line.strip())
    ]
    if len(rows) < 2:
        return []
    header = [_clean_inline(cell) for cell in rows[0]]

    def column(row, *names):
        for name in names:
            if name in header and header.index(name) < len(row):
                return _clean_inline(row[header.index(name)])
        return ""

    action_rows = []
    for row in rows[1:]:
        item = column(row, "項目", "事項", "待辦事項", "事項說明")
        if item in _PLACEHOLDER_ITEMS:
            continue
        note = column(row, "備註")
        description = item + (f"\n備註：{note}" if note and note not in {"無", "-", "—"} else "")
        owner = column(row, "負責人", "負責單位")
        deadline = column(row, "期限", "完成期限", "下次檢討日期")
        action_rows.append([
            description,
            owner if owner not in ("", "-", "—") else "待確認",
            "" if deadline in _PLACEHOLDER_DEADLINES else deadline,
        ])
    return action_rows


def compose_template_content(cluster_obj: dict, minutes_markdown: str = "") -> dict:
    """決定範本每一塊要填什麼（純函式，不碰 Word，方便單獨測試）：
    issues（議題名稱）、summary_groups（[(列點標題, [小標內容…])]）、
    decisions、action_rows（[事項說明, 負責單位, 下次檢討日期]）、title（會議主題）。"""
    cluster_content = extract_minutes_content(cluster_obj)
    sections = parse_minutes_sections(minutes_markdown)
    entries = {name: _section_entries(lines) for name, lines in sections.items()}

    summary_groups = [(name, entries.get(name, [])) for name in _SUMMARY_SECTIONS if entries.get(name)]
    if not summary_groups:
        # 沒有會議紀錄（舊的分析結果）：沿用 cluster 每個議題＋已確認事項。
        summary_groups = [(topic["name"], topic["facts"]) for topic in cluster_content["topics"]]

    issues = [topic["name"] for topic in cluster_content["topics"]]
    if not issues:
        issues = [entry.split("\n")[0] for entry in entries.get("主要討論事項", [])] or entries.get("會議主題", [])[:1]

    return {
        "title": (entries.get("會議主題") or [""])[0].split("\n")[0],
        "issues": issues,
        "summary_groups": summary_groups,
        "decisions": entries.get("決議事項") or cluster_content["decisions"],
        "action_rows": cluster_content["action_rows"] or _minutes_action_rows(sections.get("待辦事項", [])),
    }


def _parse_date(text: str) -> datetime | None:
    for pattern in ("%Y/%m/%d", "%Y-%m-%d", "%Y.%m.%d", "%Y%m%d"):
        try:
            return datetime.strptime((text or "").strip(), pattern)
        except ValueError:
            continue
    return None


# ── Word 操作小工具 ───────────────────────────────────────────────


def _strip_w14_ids(element) -> None:
    """複製出來的段落／列會帶著同一個 w14:paraId，整份文件裡 id 重複在 Word
    打開時有機會被當成需要修復，統一拿掉讓 Word 自己重新編。"""
    for node in element.iter():
        for key in [k for k in node.attrib if k.startswith("{" + _W14_NS + "}")]:
            del node.attrib[key]


def _set_paragraph_text(paragraph_el, text: str) -> None:
    """保留段落屬性（含清單編號）與第一個 run 的字型格式，其餘內容換成新文字，
    \\n 轉成段內換行。範本裡空白的儲存格沒有任何 run，只有段落標記的字型設定，
    這時改拿段落標記的格式當文字格式。"""
    paragraph_properties = paragraph_el.find(qn("w:pPr"))
    first_run = paragraph_el.find(qn("w:r"))
    run_properties = None
    if first_run is not None and first_run.find(qn("w:rPr")) is not None:
        run_properties = copy.deepcopy(first_run.find(qn("w:rPr")))
    elif paragraph_properties is not None and paragraph_properties.find(qn("w:rPr")) is not None:
        run_properties = copy.deepcopy(paragraph_properties.find(qn("w:rPr")))
    for child in list(paragraph_el):
        if child is not paragraph_properties:
            paragraph_el.remove(child)
    run = OxmlElement("w:r")
    if run_properties is not None:
        run.append(run_properties)
    for index, line in enumerate(str(text).split("\n")):
        if index:
            run.append(OxmlElement("w:br"))
        text_el = OxmlElement("w:t")
        text_el.set(_XML_SPACE, "preserve")
        text_el.text = line
        run.append(text_el)
    paragraph_el.append(run)


def _set_cell(cell, *texts) -> None:
    """依序填儲存格裡的各段落；text 是 None 的段落維持範本原樣。傳入的段數
    比儲存格現有段落少時，多出來的段落移除（至少保留一段）。"""
    paragraphs = cell._tc.findall(qn("w:p"))
    for index, paragraph in enumerate(paragraphs):
        if index < len(texts):
            if texts[index] is not None:
                _set_paragraph_text(paragraph, texts[index])
        elif index > 0:
            cell._tc.remove(paragraph)


def _unique_cells(row) -> list:
    cells = []
    for cell in row.cells:
        if not any(cell._tc is seen._tc for seen in cells):
            cells.append(cell)
    return cells


def _row_headers(table) -> list[str]:
    return [cell.text.strip() for cell in _unique_cells(table.rows[0])] if table.rows else []


def _value_cell(table, label: str):
    """表格裡「標籤儲存格」右邊那一格。標籤比對時忽略結尾冒號（全形／半形）。"""
    for row in table.rows:
        cells = _unique_cells(row)
        for index, cell in enumerate(cells[:-1]):
            if cell.text.strip().rstrip("：:").strip() == label:
                return cells[index + 1]
    return None


def _clear_between(start_el, end_el) -> None:
    node = start_el.getnext()
    while node is not None and node is not end_el:
        following = node.getnext()
        node.getparent().remove(node)
        node = following


def _fill_table_rows(table, rows: list[list[str]]) -> None:
    """表頭以下的資料列全部換成 rows，每列沿用範本最後一列（空白資料列）的格式。"""
    if len(table.rows) < 2:
        raise ValueError("會議紀錄範本格式不符，表格需要至少一列空白資料列當格式示範")
    prototype = copy.deepcopy(table.rows[-1]._tr)
    for row in list(table.rows)[1:]:
        table._tbl.remove(row._tr)
    for values in rows:
        row_el = copy.deepcopy(prototype)
        _strip_w14_ids(row_el)
        table._tbl.append(row_el)
        cells = _unique_cells(_Row(row_el, table))
        for cell, value in zip(cells, values):
            _set_cell(cell, value)


def _locate_template_parts(document) -> dict:
    """依章節標題與表格欄位名稱找出範本的各個位置，而不是寫死第幾段第幾個表格——
    公司微調範本排版（多一個空行、換個說明文字）不會讓匯出壞掉；真正找不到
    該有的標題／欄位時才報錯，訊息指出缺哪一個，不會悄悄產出一份缺章節的文件。"""
    headings = {}
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if text in (_HEADING_ISSUES, _HEADING_SUMMARY, _HEADING_DECISIONS, _HEADING_ACTIONS):
            headings[text] = paragraph._p
    tables = {"info": None, "issues": None, "actions": None, "signoff": None}
    for table in document.tables:
        headers = _row_headers(table)
        if headers[:1] == ["會議名稱"]:
            tables["info"] = table
        elif headers == _ISSUE_HEADERS:
            tables["issues"] = table
        elif headers == _ACTION_HEADERS:
            tables["actions"] = table
        elif _value_cell(table, "紀錄人") is not None:
            tables["signoff"] = table
    missing = [name for name in (_HEADING_ISSUES, _HEADING_SUMMARY, _HEADING_DECISIONS, _HEADING_ACTIONS) if name not in headings]
    missing += [label for label, key in (("基本資訊表", "info"), ("討論議題表", "issues"), ("待追蹤事項表", "actions")) if tables[key] is None]
    if missing:
        raise ValueError("會議紀錄範本格式不符，找不到：" + "、".join(missing))
    return {"headings": headings, **tables}


def build_minutes_from_template(
    meeting_title: str,
    meeting_date: str,
    cluster_obj: dict,
    recorder_name: str = "",
    template_path: str | None = None,
    meeting_location: str = "",
    meeting_chair: str = "",
    minutes_markdown: str = "",
) -> bytes:
    """打開範本、填入會議內容，回傳 .docx 的 bytes。
    template_path 預設用 TEMPLATE_PATH；範本不存在或打不開會丟 FileNotFoundError、
    格式不符會丟 ValueError，由呼叫端轉成使用者看得懂的錯誤訊息。
    meeting_location／meeting_chair 是使用者上傳音檔時選填的欄位；沒填就保留
    範本原本的「xxx」「姓名 職稱」提示，讓使用者下載後自己補。
    minutes_markdown 是 meeting_minutes.md 的內容，見 compose_template_content。"""
    path = template_path or TEMPLATE_PATH
    try:
        document = Document(path)
    except PackageNotFoundError as exc:
        # python-docx 對「檔案不存在」與「不是有效的 .docx」都丟這個例外，
        # 統一成 FileNotFoundError，呼叫端才不用認得 python-docx 的例外型別。
        raise FileNotFoundError(f"找不到或無法開啟範本檔：{path}") from exc
    parts = _locate_template_parts(document)
    headings = parts["headings"]
    content = compose_template_content(cluster_obj, minutes_markdown)
    meeting_day = _parse_date(meeting_date)

    # 基本資訊：會議名稱、日期、地點。會議時間逐字稿沒有、也沒有輸入欄位，
    # 維持範本原樣。上傳時沒填會議名稱就用會議紀錄整理出的會議主題。
    _set_cell(_value_cell(parts["info"], "會議名稱"), meeting_title or content["title"])
    if meeting_day:
        _set_cell(_value_cell(parts["info"], "會議日期"), f"{meeting_day.year}年{meeting_day.month:02d}月{meeting_day.day:02d}日")
    elif meeting_date:
        _set_cell(_value_cell(parts["info"], "會議日期"), meeting_date)
    location_cell = _value_cell(parts["info"], "會議地點")
    if meeting_location and location_cell is not None:
        _set_cell(location_cell, meeting_location)

    # 主席／紀錄人：範本是「標籤＋底線填空」的段落。紀錄人以上傳這場會議的
    # 使用者為準；沒填的就保留範本的「姓名 職稱」「姓名」提示。
    _fill_underlined_value(document, "主席：", meeting_chair)
    _fill_underlined_value(document, "紀錄人：", recorder_name)
    if parts["signoff"] is not None:
        _set_cell(
            _value_cell(parts["signoff"], "紀錄人"),
            recorder_name or None,
            meeting_day.strftime("%Y.%m.%d") if meeting_day else None,
        )

    # 一、討論議題
    issue_rows = [[str(index), name, ""] for index, name in enumerate(content["issues"], start=1)]
    _fill_table_rows(parts["issues"], issue_rows or [["", "（本次會議未整理出議題）", ""]])

    # 二、討論過程摘要：每一組（會議摘要／主要討論事項／已確認事項，舊資料則是
    # 每個議題）一個編號列點，內容是底下的圓點小標。範本裡這段放的是排版示範
    # （列點／小標／表格各一個範例），用第一個列點與第一個小標當樣式原型，
    # 其餘示範內容全部清掉。
    summary_start, summary_end = headings[_HEADING_SUMMARY], headings[_HEADING_DECISIONS]
    summary_prototypes = _paragraphs_between(summary_start, summary_end)
    if len(summary_prototypes) < 2:
        raise ValueError("會議紀錄範本格式不符，「二、討論過程摘要」底下需要至少一個列點與一個小標當格式示範")
    item_prototype, sub_prototype = copy.deepcopy(summary_prototypes[0]), copy.deepcopy(summary_prototypes[1])
    _clear_between(summary_start, summary_end)
    summary_elements = []
    for group_title, group_items in content["summary_groups"]:
        for prototype, text in [(item_prototype, group_title)] + [(sub_prototype, item) for item in group_items]:
            element = copy.deepcopy(prototype)
            _strip_w14_ids(element)
            _set_paragraph_text(element, text)
            summary_elements.append(element)
    if not summary_elements:
        element = copy.deepcopy(item_prototype)
        _strip_w14_ids(element)
        _set_paragraph_text(element, "本次會議沒有可整理的討論內容。")
        summary_elements.append(element)
    _insert_after(summary_start, summary_elements)

    # 三、決議事項
    decision_start, decision_end = headings[_HEADING_DECISIONS], headings[_HEADING_ACTIONS]
    decision_prototypes = _paragraphs_between(decision_start, decision_end)
    if not decision_prototypes:
        raise ValueError("會議紀錄範本格式不符，「三、決議事項」底下需要至少一個列點當格式示範")
    decision_prototype = copy.deepcopy(decision_prototypes[0])
    _clear_between(decision_start, decision_end)
    decision_elements = []
    for text in content["decisions"] or ["無明確決議事項。"]:
        element = copy.deepcopy(decision_prototype)
        _strip_w14_ids(element)
        _set_paragraph_text(element, text)
        decision_elements.append(element)
    _insert_after(decision_start, decision_elements)

    # 四、待追蹤事項
    action_rows = [[str(index)] + row for index, row in enumerate(content["action_rows"], start=1)]
    _fill_table_rows(parts["actions"], action_rows or [["", "無", "", ""]])

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _fill_underlined_value(document, label: str, value: str) -> None:
    """範本裡「主席：姓名 職稱」這類段落：第一個 run 是標籤、後面是底線的填空
    文字（可能被切成好幾個 run）。保留第二個 run 的底線格式放新值，後面的
    提示文字 run 全部移除。value 空白就整段不動。"""
    if not value:
        return
    for paragraph in document.paragraphs:
        if paragraph.text.strip().startswith(label):
            runs = paragraph.runs
            if len(runs) >= 2:
                runs[1].text = value
                for extra in runs[2:]:
                    extra._r.getparent().remove(extra._r)
            return


def _paragraphs_between(start_el, end_el) -> list:
    """start 與 end 之間的段落（表格不算），用來拿範本的格式示範段落。"""
    found = []
    node = start_el.getnext()
    while node is not None and node is not end_el:
        if node.tag == qn("w:p"):
            found.append(node)
        node = node.getnext()
    return found


def _insert_after(anchor_el, elements: list) -> None:
    for element in elements:
        anchor_el.addnext(element)
        anchor_el = element
