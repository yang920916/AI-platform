"""把會議紀錄／待辦事項（Markdown）轉成 .docx，給習慣用 Word 編輯會議
結果的使用者，不用再自己複製貼上、手動重新排版一次。

這裡只處理實際會用到的 Markdown 子集（標題、清單、表格、一般段落）——
來源是 LLM 依固定提示樣板（見 app.py 的 DEFAULT_FINAL_FROM_CLUSTERS_PROMPT）
產生的會議紀錄，以及 render_action_items_markdown() 產生的表格，結構穩定，
不需要完整的 Markdown 規格支援。

會議紀錄本身混雜了「已確認事項」跟 AI 依推論／不確定程度產生的段落
（合理推論事項、待確認事項、疑似語音辨識錯誤或雜訊、後續建議——這幾個
標題直接對應 DEFAULT_FINAL_FROM_CLUSTERS_PROMPT 的輸出格式）。匯出時把
兩者拆成正式稿與 AI 建議兩份文件，正式稿只留已確認、不需要人工再篩一次
才能拿去用；AI 建議則是給人工核對用的參考內容，不會被誤當成定案紀錄。
"""

import io
import re

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
_BULLET_RE = re.compile(r"^[-*]\s+(.*)$")
_NUMBERED_RE = re.compile(r"^\d+[.)]\s+(.*)$")
_TABLE_SEPARATOR_RE = re.compile(r"^\|?[\s:|-]+\|?$")

# 對應 DEFAULT_FINAL_FROM_CLUSTERS_PROMPT（app.py）輸出格式裡，屬於 AI
# 推論／不確定／建議性質的二級標題，不是會議中已確認的事實或決議。
_AI_SUGGESTION_HEADINGS = {
    "合理推論事項",
    "待確認事項",
    "疑似語音辨識錯誤或雜訊",
    "後續建議",
}


def split_minutes_markdown(minutes_markdown: str) -> tuple[str, str]:
    """依二級標題把會議紀錄 Markdown 拆成（正式稿, AI建議）兩段文字。
    無法辨識的標題一律留在正式稿，跟現行行為一致，不會讓內容憑空消失。"""
    lines = (minutes_markdown or "").splitlines()
    official_lines: list[str] = []
    suggestion_lines: list[str] = []
    target = official_lines
    for line in lines:
        heading_match = _HEADING_RE.match(line.strip())
        if heading_match and len(heading_match.group(1)) == 2:
            heading_text = heading_match.group(2).strip()
            target = suggestion_lines if heading_text in _AI_SUGGESTION_HEADINGS else official_lines
        target.append(line)
    return "\n".join(official_lines).strip(), "\n".join(suggestion_lines).strip()


def _add_table(document, table_lines: list[str]) -> None:
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in table_lines
    ]
    rows = [row for row in rows if any(cell for cell in row)]
    if not rows:
        return
    column_count = max(len(row) for row in rows)
    table = document.add_table(rows=0, cols=column_count)
    table.style = "Table Grid"
    for row_cells in rows:
        row = table.add_row()
        for index in range(column_count):
            row.cells[index].text = row_cells[index] if index < len(row_cells) else ""


def append_markdown(document, markdown_text: str) -> None:
    """把一段 Markdown 文字依行掃描，逐段轉成 docx 標題／清單／表格／段落。"""
    lines = (markdown_text or "").splitlines()
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()

        if not stripped:
            index += 1
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            document.add_heading(heading_match.group(2).strip(), level=len(heading_match.group(1)))
            index += 1
            continue

        if stripped.startswith("|"):
            table_lines = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                if not _TABLE_SEPARATOR_RE.match(lines[index].strip()):
                    table_lines.append(lines[index])
                index += 1
            _add_table(document, table_lines)
            continue

        bullet_match = _BULLET_RE.match(stripped)
        if bullet_match:
            document.add_paragraph(bullet_match.group(1).strip(), style="List Bullet")
            index += 1
            continue

        numbered_match = _NUMBERED_RE.match(stripped)
        if numbered_match:
            document.add_paragraph(numbered_match.group(1).strip(), style="List Number")
            index += 1
            continue

        document.add_paragraph(stripped)
        index += 1


def build_meeting_minutes_docx(
    meeting_title: str,
    meeting_date: str,
    minutes_markdown: str,
    action_items_markdown: str,
) -> bytes:
    """組出正式稿 .docx：標題／日期 + 會議紀錄中已確認的段落 + 待辦事項表格。
    只留已確認事項、主要討論、決議等內容，AI 推論／待確認／建議段落改由
    build_ai_suggestions_docx() 另外匯出，不混在正式稿裡。"""
    official_markdown, _ = split_minutes_markdown(minutes_markdown)
    document = Document()
    title = document.add_heading(meeting_title or "會議記錄", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if meeting_date:
        date_paragraph = document.add_paragraph(f"會議日期：{meeting_date}")
        date_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER

    append_markdown(document, official_markdown)

    if action_items_markdown and action_items_markdown.strip():
        document.add_heading("待辦事項", level=2)
        append_markdown(document, action_items_markdown)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def build_ai_suggestions_docx(
    meeting_title: str,
    meeting_date: str,
    minutes_markdown: str,
) -> bytes:
    """組出 AI 建議稿 .docx：只含會議紀錄裡合理推論、待確認、疑似辨識錯誤
    或雜訊、後續建議這幾段——都是 AI 依推論產生、尚未人工核對的內容，跟
    build_meeting_minutes_docx() 產生的正式稿分開，避免被誤當成定案紀錄。"""
    _, suggestion_markdown = split_minutes_markdown(minutes_markdown)
    document = Document()
    title = document.add_heading(f"{meeting_title or '會議記錄'}（AI 建議）", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if meeting_date:
        date_paragraph = document.add_paragraph(f"會議日期：{meeting_date}")
        date_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER

    if suggestion_markdown:
        append_markdown(document, suggestion_markdown)
    else:
        document.add_paragraph("本次會議紀錄沒有 AI 推論、待確認或建議事項。")

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
