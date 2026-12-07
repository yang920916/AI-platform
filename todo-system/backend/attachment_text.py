"""把卡片附件讀成純文字，給每日學習整理成知識用（Word、PDF、PowerPoint、Excel、純文字）。

附件是別人傳上來的檔案，一律當不可信的輸入：
  * OOXML（docx／pptx／xlsx）只用標準函式庫讀 zip＋XML，不解析含 DOCTYPE／ENTITY 的 XML（擋實體展開），解壓後的總大小與文字量都有上限。
  * PDF 用 pypdf，放在**獨立的子行程**裡讀（逾時、記憶體、頁數上限），讀壞了或卡住只影響那個子行程。
  * 圖片、掃描檔（沒有文字層）、加密檔、舊版 .doc／.xls／.ppt、太大的檔案一律略過，並回報原因（會寫進學習紀錄），不是悄悄不學。
"""

import io
import os
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from xml.etree import ElementTree

MAX_TEXT = 40_000  # 一個附件最多取幾個字（再多的部分截掉，並在紀錄寫明）
MAX_UNPACKED = 80 * 1024 * 1024
MAX_XML_PART = 12 * 1024 * 1024
MAX_PDF_PAGES = 200
PDF_TIMEOUT_SECONDS = 60
PDF_MEMORY_BYTES = 512 * 1024 * 1024
MAX_SHEETS, MAX_ROWS = 6, 300

TEXT_SUFFIXES = {".txt", ".md", ".csv", ".log", ".tsv"}
LEGACY_SUFFIXES = {".doc", ".xls", ".ppt"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg", ".heic"}


class AttachmentSkip(Exception):
    """這個附件不學，訊息就是要寫進學習紀錄的原因。"""


@dataclass
class Extracted:
    text: str
    truncated: bool


def _clip(text: str) -> Extracted:
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r", "")).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if not text:
        raise AttachmentSkip("附件裡沒有可以讀的文字")
    return Extracted(text[:MAX_TEXT], len(text) > MAX_TEXT)


def extract(filename: str, content: bytes, content_type: str = "") -> Extracted:
    suffix = PurePosixPath(filename.lower()).suffix
    if suffix in IMAGE_SUFFIXES or content_type.startswith("image/"):
        raise AttachmentSkip("圖片沒有可以讀的文字，不學")
    if suffix in LEGACY_SUFFIXES:
        raise AttachmentSkip(f"舊版 Office 格式（{suffix}）讀不了，請另存成 docx／pptx／xlsx 或 PDF")
    if suffix in TEXT_SUFFIXES:
        return _clip(_decode(content))
    if suffix == ".docx":
        return _clip(_docx(content))
    if suffix == ".pptx":
        return _clip(_pptx(content))
    if suffix == ".xlsx":
        return _clip(_xlsx(content))
    if suffix == ".pdf" or content[:5] == b"%PDF-":
        return _clip(_pdf(content))
    raise AttachmentSkip(f"不支援的格式（{suffix or '沒有副檔名'}）")


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp950"):
        try:
            return content.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    raise AttachmentSkip("文字檔的編碼讀不出來")


# ── OOXML ────────────────────────────────────────────────────────────────

def _open_zip(content: bytes) -> zipfile.ZipFile:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise AttachmentSkip("檔案損壞或不是 Office 檔案") from None
    if sum(info.file_size for info in archive.infolist()) > MAX_UNPACKED:
        raise AttachmentSkip("檔案解壓後太大")
    return archive


def _xml(archive: zipfile.ZipFile, name: str):
    info = archive.getinfo(name)
    if info.file_size > MAX_XML_PART:
        raise AttachmentSkip("檔案裡有過大的內容")
    data = archive.read(name)
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise AttachmentSkip("檔案內容含有不安全的 XML 宣告")
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError:
        raise AttachmentSkip("檔案內容讀不出來") from None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _docx(content: bytes) -> str:
    from .errors import ApiError
    from .report_submit import extract_text

    try:
        return extract_text(content)
    except ApiError as error:
        raise AttachmentSkip(error.message) from None


def _pptx(content: bytes) -> str:
    archive = _open_zip(content)
    slides = sorted(
        (name for name in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)),
        key=lambda name: int(re.findall(r"\d+", name)[-1]),
    )
    if not slides:
        raise AttachmentSkip("簡報裡沒有投影片")
    parts = []
    for index, name in enumerate(slides, start=1):
        root = _xml(archive, name)
        paragraphs = []
        for paragraph in root.iter():
            if _local(paragraph.tag) == "p":
                text = "".join(node.text or "" for node in paragraph.iter() if _local(node.tag) == "t").strip()
                if text:
                    paragraphs.append(text)
        if paragraphs:
            parts.append(f"（第 {index} 頁）\n" + "\n".join(paragraphs))
    return "\n\n".join(parts)


def _xlsx(content: bytes) -> str:
    archive = _open_zip(content)
    names = archive.namelist()
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        for item in _xml(archive, "xl/sharedStrings.xml"):
            shared.append("".join(node.text or "" for node in item.iter() if _local(node.tag) == "t"))
    sheet_names: dict[str, str] = {}
    if "xl/workbook.xml" in names:
        for node in _xml(archive, "xl/workbook.xml").iter():
            if _local(node.tag) == "sheet":
                sheet_names[node.attrib.get("name", "")] = ""
    sheets = sorted((name for name in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)), key=lambda name: int(re.findall(r"\d+", name)[-1]))
    if not sheets:
        raise AttachmentSkip("活頁簿裡沒有工作表")
    titles = list(sheet_names)
    parts = []
    for index, name in enumerate(sheets[:MAX_SHEETS]):
        rows = []
        for row in _xml(archive, name).iter():
            if _local(row.tag) != "row":
                continue
            cells = []
            for cell in row:
                if _local(cell.tag) != "c":
                    continue
                raw = next((child.text or "" for child in cell if _local(child.tag) == "v"), "")
                if cell.attrib.get("t") == "s" and raw.isdigit() and int(raw) < len(shared):
                    raw = shared[int(raw)]
                elif cell.attrib.get("t") == "inlineStr":
                    raw = "".join(node.text or "" for node in cell.iter() if _local(node.tag) == "t")
                if raw.strip():
                    cells.append(raw.strip())
            if cells:
                rows.append(" | ".join(cells))
            if len(rows) >= MAX_ROWS:
                break
        if rows:
            title = titles[index] if index < len(titles) else f"工作表 {index + 1}"
            parts.append(f"（工作表：{title}）\n" + "\n".join(rows))
    return "\n\n".join(parts)


# ── PDF（子行程）─────────────────────────────────────────────────────────

_PDF_SCRIPT = r"""
import io, sys
from pypdf import PdfReader
limit = int(sys.argv[1])
reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()))
if reader.is_encrypted:
    sys.stdout.write("ENCRYPTED")
    raise SystemExit(3)
out = []
for index, page in enumerate(reader.pages):
    if index >= limit:
        break
    out.append(page.extract_text() or "")
sys.stdout.write("\f".join(out))
"""


def _limit_child() -> None:  # pragma: no cover - 在子行程裡執行
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (PDF_MEMORY_BYTES, PDF_MEMORY_BYTES))
    except Exception:
        pass


def _pdf(content: bytes) -> str:
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": os.pathsep.join(path for path in sys.path if path), "PYTHONIOENCODING": "utf-8"}
    try:
        done = subprocess.run(
            [sys.executable, "-c", _PDF_SCRIPT, str(MAX_PDF_PAGES)], input=content, capture_output=True, timeout=PDF_TIMEOUT_SECONDS, env=env,
            preexec_fn=_limit_child,
        )
    except subprocess.TimeoutExpired:
        raise AttachmentSkip("PDF 讀取逾時（檔案太大或太複雜）") from None
    if done.returncode == 3:
        raise AttachmentSkip("PDF 有加密，讀不了")
    if done.returncode != 0:
        error = done.stderr.decode("utf-8", "replace")
        if "No module named 'pypdf'" in error:
            raise AttachmentSkip("伺服器沒有安裝讀取 PDF 的套件（pypdf）")
        raise AttachmentSkip("PDF 讀不出來（檔案損壞或格式特殊）")
    text = done.stdout.decode("utf-8", "replace").replace("\f", "\n\n")
    if not text.strip():
        raise AttachmentSkip("PDF 沒有文字層（可能是掃描檔），不學")
    return re.sub(r"(?<=[一-鿿])[ \t]+(?=[一-鿿])", "", text)  # 清掉中文字之間多出來的空白
