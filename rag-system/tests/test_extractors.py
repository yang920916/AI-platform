"""檔案轉文字（backend/extractors.py）：純文字編碼、Word 的標題／清單／表格、
各種不支援或惡意的輸入，以及 PDF 的子行程讀取與頁首頁尾清理。"""

import io
import zipfile

import pytest

from backend import chunker, extractors

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx(body_xml: str, styles_xml: str | None = None, extra: dict | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(
            "word/document.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}"><w:body>{body_xml}</w:body></w:document>',
        )
        if styles_xml is not None:
            archive.writestr(
                "word/styles.xml", f'<?xml version="1.0" encoding="UTF-8"?><w:styles xmlns:w="{W}">{styles_xml}</w:styles>',
            )
        for name, content in (extra or {}).items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _p(text: str, style: str | None = None, bullet: bool = False, outline: int | None = None) -> str:
    properties = ""
    if style:
        properties += f'<w:pStyle w:val="{style}"/>'
    if bullet:
        properties += '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
    if outline is not None:
        properties += f'<w:outlineLvl w:val="{outline}"/>'
    ppr = f"<w:pPr>{properties}</w:pPr>" if properties else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


def _tbl(rows: list[list[str]]) -> str:
    body = "".join(
        "<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in row) + "</w:tr>"
        for row in rows
    )
    return f"<w:tbl>{body}</w:tbl>"


def _pdf(text: str | None) -> bytes:
    """最小的單頁 PDF（Helvetica、ASCII 文字），text=None 是沒有任何文字的空白頁。"""
    stream = "" if text is None else f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


# ---------------------------------------------------------------------------
# 純文字
# ---------------------------------------------------------------------------


def test_plain_text_encodings():
    text = "退貨政策\n七天鑑賞期內可全額退款。"
    for data in (text.encode("utf-8"), text.encode("utf-8-sig"), text.encode("cp950"), text.encode("utf-16")):
        result = extractors.extract("policy.txt", data)
        assert result.kind == "text" and result.text == text and result.title == "policy"


def test_markdown_extension_is_accepted_and_unknown_extensions_are_not():
    assert extractors.extract("notes.md", "# 標題\n內容".encode()).text.startswith("# 標題")
    with pytest.raises(extractors.ExtractionError, match="不是支援的格式"):
        extractors.extract("data.csv", b"a,b,c\n1,2,3")


def test_empty_and_oversized_files_are_rejected(monkeypatch):
    with pytest.raises(extractors.ExtractionError, match="空的"):
        extractors.extract("a.txt", b"")
    monkeypatch.setattr(extractors.config, "max_upload_mb", 0)
    with pytest.raises(extractors.ExtractionError, match="上限"):
        extractors.extract("a.txt", b"hello")


def test_text_longer_than_the_limit_is_rejected(monkeypatch):
    monkeypatch.setattr(extractors.config, "max_extract_chars", 20)
    with pytest.raises(extractors.ExtractionError, match="上限"):
        extractors.extract("long.txt", ("很長的內容。" * 10).encode())


def test_binary_garbage_is_not_treated_as_text():
    with pytest.raises(extractors.ExtractionError):
        extractors.extract("weird.txt", b"\x00\x01\x02\x03\xff\xfe\x00\x00" * 40)


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------


def test_docx_headings_lists_and_tables_become_markdown():
    body = (
        _p("員工手冊", "Title")
        + _p("請假辦法", "Heading1")
        + _p("特休假依年資計算。")
        + _p("申請流程", "Heading2")
        + _p("先向主管提出", bullet=True)
        + _p("再由人資核准", bullet=True)
        + _tbl([["年資", "天數"], ["滿一年", "7"], ["滿三年", "14"]])
        + "<w:p/>"
    )
    result = extractors.extract("手冊.docx", _docx(body))
    assert result.kind == "docx" and result.title == "手冊"
    assert result.text.splitlines() == [
        "# 員工手冊", "# 請假辦法", "特休假依年資計算。", "## 申請流程",
        "- 先向主管提出", "- 再由人資核准", "年資 | 天數", "滿一年 | 7", "滿三年 | 14",
    ]


def test_docx_localised_heading_styles_and_outline_levels():
    styles = (
        '<w:style w:styleId="a3"><w:name w:val="標題 1"/></w:style>'
        '<w:style w:styleId="a4"><w:name w:val="heading 2"/></w:style>'
    )
    body = _p("第一部分", "a3") + _p("細節", "a4") + _p("用大綱階層標示的標題", outline=2) + _p("內文")
    result = extractors.extract("a.docx", _docx(body, styles))
    assert result.text.splitlines() == ["# 第一部分", "## 細節", "### 用大綱階層標示的標題", "內文"]


def test_docx_merged_cells_do_not_repeat_and_images_are_reported():
    table = _tbl([["總計", "總計", "100"]])
    result = extractors.extract("a.docx", _docx(table, extra={"word/media/image1.png": b"x", "word/media/image2.png": b"x"}))
    assert result.text == "總計 | 100"
    assert any("2 張圖片" in warning for warning in result.warnings)


def test_docx_text_feeds_the_heading_chunker():
    body = _p("員工手冊", "Title")
    for chapter in ("請假辦法", "出差辦法"):
        body += _p(chapter, "Heading1") + "".join(_p("這一節的詳細規定內容。" * 12) for _ in range(4))
    result = extractors.extract("手冊.docx", _docx(body))
    drafts = chunker.plan_chunks(result.text, strategy="heading-v1", title=result.title, target_chars=300, max_chars=500)
    paths = {draft.heading_path for draft in drafts}
    assert any(path[-1] == "請假辦法" for path in paths) and any(path[-1] == "出差辦法" for path in paths)


def test_other_office_formats_and_broken_files_get_clear_messages():
    excel = io.BytesIO()
    with zipfile.ZipFile(excel, "w") as archive:
        archive.writestr("xl/workbook.xml", "<workbook/>")
    with pytest.raises(extractors.ExtractionError, match="Excel"):
        extractors.extract("report.docx", excel.getvalue())

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("ppt/presentation.xml", "<p/>")
    with pytest.raises(extractors.ExtractionError, match="PowerPoint"):
        extractors.extract("slides.docx", buffer.getvalue())

    with pytest.raises(extractors.ExtractionError, match="無法讀取"):
        extractors.extract("broken.docx", b"PK\x03\x04 this is not a real zip archive")
    with pytest.raises(extractors.ExtractionError, match="舊版 Office"):
        extractors.extract("old.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    with pytest.raises(extractors.ExtractionError, match="圖片"):
        extractors.extract("scan.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)


def test_docx_member_size_limit_blocks_decompression_bombs(monkeypatch):
    monkeypatch.setattr(extractors, "_DOCX_MAX_MEMBER_BYTES", 100)
    with pytest.raises(extractors.ExtractionError, match="太大"):
        extractors.extract("bomb.docx", _docx(_p("內容" * 200)))


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def test_pdf_page_cleaning_removes_page_numbers_headers_and_cjk_spacing():
    pages = [f"某某公司內部文件\n第 {n} 頁\n權 限 矩 陣 說 明 {n}\n第{n}項內容\n{n}" for n in range(1, 6)]
    cleaned = extractors._clean_pdf_pages(pages)
    assert cleaned[0] == ["權限矩陣說明 1", "第1項內容"]
    assert all("某某公司內部文件" not in line for lines in cleaned for line in lines)


def test_pdf_with_a_text_layer(monkeypatch):
    pytest.importorskip("pypdf")
    result = extractors.extract("spec.pdf", _pdf("Hello PX200 warranty three years"))
    assert result.kind == "pdf" and result.pages == 1
    assert "PX200" in result.text and result.title == "spec"


def test_pdf_detected_by_content_not_extension():
    pytest.importorskip("pypdf")
    assert "PX200" in extractors.extract("renamed.txt", _pdf("Model PX200")).text


def test_scanned_or_blank_pdf_is_reported_not_silently_empty():
    pytest.importorskip("pypdf")
    with pytest.raises(extractors.ExtractionError, match="掃描檔"):
        extractors.extract("scan.pdf", _pdf(None))


def test_encrypted_pdf_is_reported():
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    writer.add_blank_page(200, 200)
    writer.encrypt("secret")
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(extractors.ExtractionError, match="密碼"):
        extractors.extract("locked.pdf", buffer.getvalue())


def test_pdf_page_limit(monkeypatch):
    pytest.importorskip("pypdf")
    monkeypatch.setattr(extractors.config, "max_pdf_pages", 0)
    with pytest.raises(extractors.ExtractionError, match="超過 0 頁"):
        extractors.extract("a.pdf", _pdf("hello"))


def test_corrupt_pdf_is_reported_without_crashing_the_service():
    pytest.importorskip("pypdf")
    with pytest.raises(extractors.ExtractionError, match="無法讀取"):
        extractors.extract("bad.pdf", b"%PDF-1.4\nthis is not really a pdf\n%%EOF")
