"""最終版繳交區：檢查上傳的 Word 檔，並抽出純文字。

繳交的檔案原樣保存（只增不改），同時存一份抽出來的純文字，之後要把最終版寫進管理部專用知識庫、學習管理部的寫作方式時用。
這裡只做檢查與抽字，不做任何學習、也不把內容傳到任何地方。python-docx 在函式裡才載入：沒裝只影響繳交，不會讓服務起不來。
"""

import io
import zipfile

from .errors import ApiError

MAX_TEXT = 200_000
MAX_UNPACKED = 80 * 1024 * 1024  # 解壓後的總大小上限：擋住壓縮炸彈
DOCX_SUFFIX = ".docx"


def check_filename(filename: str) -> None:
    if not filename.lower().endswith(DOCX_SUFFIX):
        raise ApiError("最終版請繳交 Word 檔（.docx）。從「月報草稿」匯出 Word、修改完再繳交就是這種格式。", 422)


def extract_text(content: bytes) -> str:
    """確認這真的是 .docx，回傳抽出的純文字（段落與表格依原本的順序）。不是 Word 檔就丟 422，沒裝 python-docx 丟 503。"""
    if not content:
        raise ApiError("檔案是空的", 422)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_UNPACKED:
                raise ApiError("這個檔案解壓後太大，不像一般的月報。", 422)
            if "word/document.xml" not in archive.namelist():
                raise ApiError("這不是 Word 檔（.docx）。", 422)
    except zipfile.BadZipFile:
        raise ApiError("這不是 Word 檔（.docx）：檔案內容不是有效的 Word 格式。", 422) from None
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError:
        raise ApiError("伺服器沒有安裝 python-docx，暫時不能繳交 Word 檔。", 503) from None
    try:
        document = Document(io.BytesIO(content))
    except Exception:
        raise ApiError("這個 Word 檔讀不開，請確認檔案沒有損壞。", 422) from None
    lines: list[str] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = Paragraph(child, document).text.strip()
            if text:
                lines.append(text)
        elif tag == "tbl":
            for row in Table(child, document).rows:
                seen: list = []
                cells: list[str] = []
                for cell in row.cells:
                    if cell._tc in seen:  # 合併的儲存格只取一次
                        continue
                    seen.append(cell._tc)
                    cells.append(" ".join(cell.text.split()))
                if any(cells):
                    lines.append(" | ".join(cells))
    return "\n".join(lines)[:MAX_TEXT]
