"""把使用者上傳的檔案轉成可以編輯、可以切塊的文字（PDF／Word／純文字）。

這個模組只做「檔案 → 文字」，不寫資料庫、不呼叫 embedding：後端把結果回給
管理頁，使用者確認標題與內文之後才走既有的新增知識流程，所以抽字結果不會
未經檢視就進入知識庫。

幾個刻意的選擇：
- 格式以「內容」為準，不只看副檔名（改了副檔名的 PDF、Office 壓縮格式的 .txt
  都能正確判斷）。
- PDF 是不可信的輸入：在獨立子行程裡用 pypdf 讀，並設逾時、記憶體上限與頁數／
  文字量上限，壞掉或惡意的檔案不會拖垮服務。只讀有文字層的 PDF，不做 OCR；
  讀不到文字就明講是掃描檔，而不是默默存一份空的知識。
- Word（.docx）直接讀壓縮包裡的 XML（標準函式庫，沒有額外相依），這樣能保留
  標題層級：「標題 1／Heading 2」會轉成 Markdown 的 # 標題，切塊器就能依章節
  切，檢索結果也帶得出「文件 › 章節」的出處。表格每列一行、用「 | 」隔開。
- 單一成員與總解壓大小有上限（壓縮炸彈）、文字總量有上限。
"""

import io
import json
import os
import re
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from .config import config

SUPPORTED_EXTENSIONS = (".pdf", ".docx", ".txt", ".md")

_DOCX_MAX_MEMBER_BYTES = 30 * 1024 * 1024
_DOCX_MAX_STYLES_BYTES = 5 * 1024 * 1024
_DOCX_MAX_TOTAL_BYTES = 300 * 1024 * 1024

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class ExtractionError(ValueError):
    """訊息會直接顯示給使用者，請寫成白話說明。"""


@dataclass
class ExtractedDocument:
    title: str
    text: str
    kind: str  # pdf | docx | text
    pages: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def characters(self) -> int:
        return len(self.text)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def sniff_format(data: bytes) -> str:
    """依檔案內容判斷：pdf／zip（docx、xlsx、pptx 等 Office 新格式）／ole（舊版
    .doc／.xls／.ppt）／image／other。"""
    head = data[:16]
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "ole"
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image"
    return "other"


def _safe_name(filename: str) -> str:
    name = os.path.basename((filename or "").replace("\\", "/")).strip()
    return name or "未命名檔案"


def extract(filename: str, data: bytes) -> ExtractedDocument:
    """讀出檔案文字；格式不支援、損毀、加密或沒有文字時丟 ExtractionError。"""
    name = _safe_name(filename)
    stem, extension = os.path.splitext(name)
    extension = extension.lower()

    if not data:
        raise ExtractionError(f"「{name}」是空的檔案。")
    if len(data) > config.max_upload_mb * 1024 * 1024:
        raise ExtractionError(f"「{name}」超過 {config.max_upload_mb} MB 的上限，請拆成較小的檔案。")

    detected = sniff_format(data)
    title = stem.strip() or name

    if detected == "pdf":
        text, pages, warnings = _extract_pdf(name, data)
        kind = "pdf"
    elif detected == "zip":
        kind = "docx"
        text, warnings = _extract_docx(name, data)
        pages = None
    elif detected == "ole":
        raise ExtractionError(
            f"「{name}」是舊版 Office 檔（.doc），請先在 Word 另存為 .docx 再上傳。"
        )
    elif detected == "image":
        raise ExtractionError(
            f"「{name}」是圖片檔，系統無法讀取圖片裡的文字，請改傳 Word、有文字層的 PDF 或文字檔。"
        )
    else:
        if extension not in (".txt", ".md"):
            raise ExtractionError(
                f"「{name}」不是支援的格式，請上傳 PDF、Word（.docx）、TXT 或 MD 檔。"
            )
        text, warnings = _extract_plain_text(name, data), []
        kind, pages = "text", None

    text = _normalize_text(text)
    if not text:
        raise ExtractionError(f"「{name}」沒有讀到任何文字。")
    if len(text) > config.max_extract_chars:
        raise ExtractionError(
            f"「{name}」的文字有 {len(text):,} 字，超過 {config.max_extract_chars:,} 字的上限，請拆成多份檔案。"
        )
    return ExtractedDocument(title=title, text=text, kind=kind, pages=pages, warnings=warnings)


def _normalize_text(text: str) -> str:
    lines = [line.rstrip() for line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ---------------------------------------------------------------------------
# 純文字
# ---------------------------------------------------------------------------


def _looks_like_text(text: str) -> bool:
    if not text:
        return False
    readable = sum(1 for char in text if char.isprintable() or char in "\n\r\t")
    return readable / len(text) >= 0.97


def _extract_plain_text(name: str, data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    elif b"\x00" in data:
        half = max(len(data) // 2, 1)
        for encoding, zeros in (("utf-16-le", data[1::2].count(0)), ("utf-16-be", data[0::2].count(0))):
            if zeros > half * 0.3:
                try:
                    decoded = data.decode(encoding)
                except UnicodeDecodeError:
                    continue
                if _looks_like_text(decoded):
                    return decoded
        raise ExtractionError(
            f"「{name}」不是純文字檔（內容含有無法辨識的資料），請用文字編輯器另存為 UTF-8 的 .txt 或 .md 後再上傳。"
        )
    # 台灣 Windows 記事本的舊檔常是 Big5（cp950），UTF-8 讀不了再試一次。
    for encoding in ("utf-8-sig", "cp950"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExtractionError(f"無法辨識「{name}」的文字編碼，請另存為 UTF-8 後再上傳。")


# ---------------------------------------------------------------------------
# Word（.docx）
# ---------------------------------------------------------------------------


def _w(tag: str) -> str:
    return f"{{{_W}}}{tag}"


_HEADING_NAME = re.compile(r"^(?:heading|標題)\s*(\d)\b", re.IGNORECASE)
_HEADING_ID = re.compile(r"^heading(\d)$", re.IGNORECASE)


def _style_names(archive: zipfile.ZipFile) -> dict[str, str]:
    """styleId → 樣式名稱（小寫）。中文版 Word 的樣式 id 多半仍是 Heading1，
    但名稱會是「標題 1」；兩個都認。"""
    try:
        info = archive.getinfo("word/styles.xml")
    except KeyError:
        return {}
    if info.file_size > _DOCX_MAX_STYLES_BYTES:
        return {}
    try:
        root = ET.fromstring(archive.read(info))
    except ET.ParseError:
        return {}
    names: dict[str, str] = {}
    for style in root.iter(_w("style")):
        style_id = style.get(_w("styleId"))
        name = style.find(_w("name"))
        if style_id and name is not None and name.get(_w("val")):
            names[style_id] = name.get(_w("val")).lower()
    return names


def _heading_level(paragraph: ET.Element, styles: dict[str, str]) -> int | None:
    properties = paragraph.find(_w("pPr"))
    if properties is None:
        return None
    style = properties.find(_w("pStyle"))
    if style is not None:
        style_id = style.get(_w("val")) or ""
        name = styles.get(style_id, style_id.lower())
        match = _HEADING_NAME.match(name) or _HEADING_ID.match(style_id)
        if match:
            return max(1, min(6, int(match.group(1))))
        if name in ("title", "標題", "subtitle", "副標題") or style_id.lower() == "title":
            return 1
    outline = properties.find(_w("outlineLvl"))
    if outline is not None:
        try:
            return max(1, min(6, int(outline.get(_w("val"))) + 1))
        except (TypeError, ValueError):
            return None
    return None


def _paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for element in paragraph.iter():
        tag = element.tag
        if tag == _w("t") and element.text:
            parts.append(element.text)
        elif tag == _w("tab"):
            parts.append("\t")
        elif tag in (_w("br"), _w("cr")):
            parts.append("\n")
        elif tag == _w("noBreakHyphen"):
            parts.append("-")
    return "".join(parts)


def _render_paragraph(paragraph: ET.Element, styles: dict[str, str]) -> str | None:
    text = " ".join(_paragraph_text(paragraph).split())
    if not text:
        return None
    level = _heading_level(paragraph, styles)
    if level:
        return f"{'#' * level} {text}"
    properties = paragraph.find(_w("pPr"))
    if properties is not None and properties.find(_w("numPr")) is not None:
        return f"- {text}"
    return text


def _render_table(table: ET.Element) -> list[str]:
    lines: list[str] = []
    for row in table.findall(_w("tr")):
        cells: list[str] = []
        for cell in row.findall(_w("tc")):
            cell_text = " ".join(" ".join(_paragraph_text(p).split()) for p in cell.iter(_w("p"))).strip()
            # 合併儲存格不會重複同一份文字
            if cell_text and (not cells or cells[-1] != cell_text):
                cells.append(cell_text)
        if cells:
            lines.append(" | ".join(cells))
    return lines


def _render_block(element: ET.Element, styles: dict[str, str], lines: list[str]) -> None:
    tag = element.tag
    if tag == _w("p"):
        rendered = _render_paragraph(element, styles)
        if rendered:
            lines.append(rendered)
    elif tag == _w("tbl"):
        lines.extend(_render_table(element))
    elif tag == _w("sdt"):
        content = element.find(_w("sdtContent"))
        if content is not None:
            for child in content:
                _render_block(child, styles, lines)


def _extract_docx(name: str, data: bytes) -> tuple[str, list[str]]:
    unreadable = ExtractionError(f"無法讀取「{name}」，檔案可能已損毀、受密碼保護，或不是 Word 文件。")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise unreadable from exc

    with archive:
        members = {info.filename: info for info in archive.infolist()}
        if "word/document.xml" not in members:
            if "xl/workbook.xml" in members:
                raise ExtractionError(f"「{name}」是 Excel 試算表，目前只支援 PDF、Word、TXT 與 MD。")
            if "ppt/presentation.xml" in members:
                raise ExtractionError(f"「{name}」是 PowerPoint 簡報，目前只支援 PDF、Word、TXT 與 MD。")
            raise unreadable
        if sum(info.file_size for info in members.values()) > _DOCX_MAX_TOTAL_BYTES:
            raise ExtractionError(f"「{name}」解壓縮後太大，無法讀取。")
        document_info = members["word/document.xml"]
        if document_info.file_size > _DOCX_MAX_MEMBER_BYTES:
            raise ExtractionError(f"「{name}」的內容太大，請拆成較小的檔案。")
        try:
            root = ET.fromstring(archive.read(document_info))
        except (ET.ParseError, zipfile.BadZipFile, RuntimeError) as exc:
            raise unreadable from exc
        styles = _style_names(archive)
        images = sum(1 for member in members if member.startswith("word/media/"))

    body = root.find(_w("body"))
    if body is None:
        raise unreadable
    lines: list[str] = []
    for child in body:
        _render_block(child, styles, lines)

    warnings = []
    if images:
        warnings.append(f"文件內有 {images} 張圖片，圖片裡的文字沒有被讀取。")
    return "\n".join(lines), warnings


# ---------------------------------------------------------------------------
# PDF（只讀有文字層的；在子行程裡執行）
# ---------------------------------------------------------------------------

# 讀 stdin 的 PDF 位元組、印出一行 JSON。pypdf 沒裝、加密或損毀都用 error 欄位
# 回報，不丟例外；主程式依它轉成使用者看得懂的訊息。
_PDF_WORKER = r"""
import io, json, logging, sys
logging.disable(logging.CRITICAL)
try:
    import resource
    limit = int(sys.argv[1])
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
except Exception:
    pass
max_pages, max_chars = int(sys.argv[2]), int(sys.argv[3])
def done(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.exit(0)
try:
    from pypdf import PdfReader
except Exception:
    done({"error": "missing"})
try:
    reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()))
    if reader.is_encrypted:
        try:
            unlocked = reader.decrypt("")
        except Exception:
            unlocked = 0
        if not unlocked:
            done({"error": "encrypted"})
    total = len(reader.pages)
    if total > max_pages:
        done({"error": "too_many_pages", "pages": total})
    pages, used = [], 0
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        pages.append(text)
        used += len(text)
        if used > max_chars:
            break
    done({"pages": pages, "total": total})
except SystemExit:
    raise
except BaseException:
    done({"error": "unreadable"})
"""

_PDF_NUMBER_LINE = re.compile(
    r"^\s*(?:第\s*\d+\s*頁|[-–—]\s*\d+\s*[-–—]|\d+\s*/\s*\d+|(?:page|p\.)\s*\d+(?:\s*(?:of|/)\s*\d+)?|\d{1,3})\s*$",
    re.IGNORECASE,
)


def _read_pdf_pages(name: str, data: bytes) -> tuple[list[str], int]:
    unreadable = ExtractionError(f"無法讀取「{name}」，檔案可能已損毀，或不是有文字層的 PDF。")
    try:
        completed = subprocess.run(
            [
                sys.executable, "-c", _PDF_WORKER,
                str(config.pdf_worker_memory_mb * 1024 * 1024), str(config.max_pdf_pages), str(config.max_extract_chars),
            ],
            input=data, capture_output=True, timeout=config.pdf_parse_timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError(f"讀取「{name}」花太久被中止，檔案可能太複雜，請縮小或拆開後再上傳。") from exc
    except OSError as exc:
        raise ExtractionError("目前無法讀取 PDF，請聯絡系統管理者。") from exc
    try:
        result = json.loads(completed.stdout.decode("utf-8", errors="replace") or "{}")
    except ValueError as exc:
        raise unreadable from exc
    error = result.get("error")
    if error == "missing":
        raise ExtractionError("系統還沒有安裝讀取 PDF 的套件（pypdf），請聯絡系統管理者。")
    if error == "encrypted":
        raise ExtractionError(f"「{name}」受密碼保護，請先解除保護後再上傳。")
    if error == "too_many_pages":
        raise ExtractionError(
            f"「{name}」有 {result.get('pages')} 頁，超過 {config.max_pdf_pages} 頁的上限，請拆成較小的檔案。"
        )
    if error or not isinstance(result.get("pages"), list):
        raise unreadable
    return [str(page) for page in result["pages"]], int(result.get("total") or len(result["pages"]))


def _tidy_pdf_line(line: str) -> str:
    # 有些 PDF 輸出（例如 macOS 的列印成 PDF）會在中文字之間插入空白：「權 限 矩 陣」。
    line = re.sub(r"(?<=[㐀-鿿])[ \t]+(?=[㐀-鿿])", "", line)
    return " ".join(line.split())


def _clean_pdf_pages(pages: list[str]) -> list[list[str]]:
    """每頁整理成乾淨的行：去掉中文字間多餘的空白、頁碼、以及每頁重複出現的頁首
    頁尾（頁數夠多、而且完全相同的短行出現在六成以上頁面）。只刪「完全相同」的
    行：依序編號的標題（第一章、Step 1…）是真內容，不能因為只差一個數字就刪。"""
    cleaned = [[_tidy_pdf_line(line) for line in page.splitlines()] for page in pages]
    cleaned = [[line for line in lines if line and not _PDF_NUMBER_LINE.match(line)] for lines in cleaned]
    if len(cleaned) >= 4:
        counts: dict[str, int] = {}
        for lines in cleaned:
            for line in {line for line in lines if len(line) <= 40}:
                counts[line] = counts.get(line, 0) + 1
        repeated = {line for line, count in counts.items() if count >= max(3, 0.6 * len(cleaned))}
        cleaned = [[line for line in lines if line not in repeated] for lines in cleaned]
    return cleaned


def _extract_pdf(name: str, data: bytes) -> tuple[str, int, list[str]]:
    pages, total = _read_pdf_pages(name, data)
    cleaned = _clean_pdf_pages(pages)
    non_empty = [lines for lines in cleaned if lines]
    if not non_empty:
        raise ExtractionError(
            f"「{name}」沒有可以讀取的文字，可能是掃描檔或純圖片的 PDF。"
            "請改傳有文字層的 PDF 或 Word 檔，掃描檔需要先做文字辨識（OCR）。"
        )
    warnings = []
    blank = len(pages) - len(non_empty)
    if blank > 0:
        warnings.append(f"有 {blank} 頁沒有讀到文字（可能是圖片或掃描頁）。")
    if len(pages) < total:
        warnings.append(f"文字量已達上限，只讀取了前 {len(pages)} 頁（共 {total} 頁）。")
    text = "\n\n".join("\n".join(lines) for lines in non_empty)
    return text, total, warnings
