"""附件文字抽取：Word、PowerPoint、Excel、PDF、純文字；讀不了的（圖片、掃描檔、加密、舊版格式、壞檔、不安全的 XML）一律略過並寫明原因。"""

import io
import zipfile

import pytest

from backend import attachment_text
from backend.attachment_text import AttachmentSkip, extract


def make_zip(parts: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return buffer.getvalue()


NS = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'


def pptx(*slides: list[str]) -> bytes:
    return make_zip({
        f"ppt/slides/slide{number}.xml": f'<p:sld xmlns:p="x" {NS}>' + "".join(f"<a:p><a:r><a:t>{text}</a:t></a:r></a:p>" for text in texts) + "</p:sld>"
        for number, texts in enumerate(slides, start=1)
    })


def xlsx(rows: list[list[str | int]], title="預算") -> bytes:
    strings = [cell for row in rows for cell in row if isinstance(cell, str)]
    sheet = "".join(
        "<row>" + "".join(f'<c t="s"><v>{strings.index(cell)}</v></c>' if isinstance(cell, str) else f"<c><v>{cell}</v></c>" for cell in row) + "</row>" for row in rows
    )
    return make_zip({
        "xl/workbook.xml": f'<workbook xmlns="x"><sheets><sheet name="{title}"/></sheets></workbook>',
        "xl/sharedStrings.xml": "<sst>" + "".join(f"<si><t>{text}</t></si>" for text in strings) + "</sst>",
        "xl/worksheets/sheet1.xml": f"<worksheet><sheetData>{sheet}</sheetData></worksheet>",
    })


def text_pdf(text="Hello report") -> bytes:
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = f"BT /F1 18 Tf 20 100 Td ({text}) Tj ET"
    objects[3] = f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream"
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode() + "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode()
    return out + f"trailer\n<< /Root 1 0 R /Size {len(objects) + 1} >>\nstartxref\n{xref}\n%%EOF\n".encode()


def skipped(filename, content, content_type=""):
    with pytest.raises(AttachmentSkip) as error:
        extract(filename, content, content_type)
    return str(error.value)


def test_plain_text_in_common_encodings():
    assert extract("a.txt", "第一行\r\n第二行".encode()).text == "第一行\n第二行"
    assert extract("a.md", "﻿# 標題".encode("utf-8")).text == "# 標題"
    assert extract("a.csv", "姓名,部門\n王小美,管理部".encode("cp950")).text.startswith("姓名,部門")
    assert "沒有可以讀的文字" in skipped("empty.txt", b"  \n ")


def test_word_powerpoint_and_excel_are_read_in_order():
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("第一段")
    grid = document.add_table(rows=1, cols=2)
    grid.rows[0].cells[0].text, grid.rows[0].cells[1].text = "系統", "狀態"
    buffer = io.BytesIO()
    document.save(buffer)
    assert extract("手冊.docx", buffer.getvalue()).text.splitlines() == ["第一段", "系統 | 狀態"]

    slides = extract("簡報.pptx", pptx(["封面", "副標"], ["第二頁重點"])).text
    assert "（第 1 頁）\n封面\n副標" in slides and "（第 2 頁）\n第二頁重點" in slides
    sheet = extract("預算.xlsx", xlsx([["項目", "金額"], ["伺服器", 1200]])).text
    assert sheet.startswith("（工作表：預算）") and "項目 | 金額" in sheet and "伺服器 | 1200" in sheet


def test_pdf_is_read_in_a_child_process():
    pytest.importorskip("pypdf")
    result = extract("說明.pdf", text_pdf("Quarterly report"))
    assert "Quarterly report" in result.text


def test_pdf_problems_each_say_why():
    pypdf = pytest.importorskip("pypdf")
    blank = pypdf.PdfWriter()
    blank.add_blank_page(width=200, height=200)
    scanned = io.BytesIO()
    blank.write(scanned)
    assert "沒有文字層" in skipped("掃描.pdf", scanned.getvalue())
    locked = pypdf.PdfWriter()
    locked.add_blank_page(width=200, height=200)
    locked.encrypt("secret")
    secret = io.BytesIO()
    locked.write(secret)
    assert "有加密" in skipped("加密.pdf", secret.getvalue())
    assert "讀不出來" in skipped("壞.pdf", b"%PDF-1.4 this is garbage")
    assert "PDF" in skipped("偽裝.dat", b"%PDF-1.4 garbage"), "靠內容辨認，不只看副檔名"


def test_a_pdf_that_takes_too_long_is_given_up(monkeypatch):
    pytest.importorskip("pypdf")
    monkeypatch.setattr(attachment_text, "_PDF_SCRIPT", "import time\ntime.sleep(5)")
    monkeypatch.setattr(attachment_text, "PDF_TIMEOUT_SECONDS", 0.5)
    assert "逾時" in skipped("慢.pdf", b"%PDF-1.4 x")


def test_unsupported_and_unsafe_files_are_skipped_with_a_reason():
    assert "圖片沒有可以讀的文字" in skipped("畫面.png", b"\x89PNG")
    assert "圖片" in skipped("無副檔名", b"data", content_type="image/jpeg")
    for legacy in ("舊.doc", "舊.xls", "舊.ppt"):
        assert "舊版 Office" in skipped(legacy, b"\xd0\xcf\x11\xe0")
    assert "不支援的格式（.exe）" in skipped("x.exe", b"MZ")
    assert "沒有副檔名" in skipped("README", b"plain")
    assert "損壞" in skipped("壞.pptx", b"not a zip") and "損壞" in skipped("壞.xlsx", b"not a zip")
    assert "沒有投影片" in skipped("空.pptx", make_zip({"ppt/other.xml": "<x/>"}))
    assert "沒有工作表" in skipped("空.xlsx", make_zip({"xl/other.xml": "<x/>"}))


def test_xml_with_entity_declarations_is_refused():
    bomb = '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaaaaaa">]><p:sld xmlns:p="x" ' + NS + "><a:p><a:t>&a;</a:t></a:p></p:sld>"
    assert "不安全的 XML" in skipped("炸彈.pptx", make_zip({"ppt/slides/slide1.xml": bomb}))


def test_huge_archives_and_long_text_are_capped(monkeypatch):
    monkeypatch.setattr(attachment_text, "MAX_UNPACKED", 100)
    assert "解壓後太大" in skipped("大.pptx", pptx(["x" * 500]))
    monkeypatch.undo()
    monkeypatch.setattr(attachment_text, "MAX_TEXT", 50)
    result = extract("長.txt", ("字" * 200).encode())
    assert len(result.text) == 50 and result.truncated is True
