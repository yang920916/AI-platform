import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
import zipfile
from pathlib import Path


MEETING_DIR = Path(__file__).resolve().parents[1]
MODULE_PATH = MEETING_DIR / "app" / "reference_material.py"
SPEC = importlib.util.spec_from_file_location("reference_material", MODULE_PATH)
ref = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(ref)


NS = (
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)
REL_NS = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'


def shape(text, placeholder=None):
    ph = f'<p:ph type="{placeholder}"/>' if placeholder else ""
    paragraphs = "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in text.split("\n"))
    return (
        f"<p:sp><p:nvSpPr><p:cNvPr id=\"1\" name=\"s\"/><p:cNvSpPr/><p:nvPr>{ph}</p:nvPr></p:nvSpPr>"
        f"<p:txBody>{paragraphs}</p:txBody></p:sp>"
    )


def slide_xml(*shapes, hidden=False):
    show = ' show="0"' if hidden else ""
    return f'<p:sld {NS}{show}><p:cSld><p:spTree>{"".join(shapes)}</p:spTree></p:cSld></p:sld>'


def table_frame(rows):
    body = "".join(
        "<a:tr>" + "".join(f"<a:tc><a:txBody><a:p><a:r><a:t>{cell}</a:t></a:r></a:p></a:txBody></a:tc>" for cell in row) + "</a:tr>"
        for row in rows
    )
    return f"<p:graphicFrame><a:graphic><a:graphicData><a:tbl>{body}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"


def build_pptx(extra_members=None) -> bytes:
    """三張投影片：播放順序是 slide2 → slide1 → slide3（slide3 為隱藏頁），
    驗證順序依 presentation.xml 而不是檔名。"""
    members = {
        "ppt/presentation.xml": (
            f'<p:presentation {NS}><p:sldIdLst>'
            '<p:sldId id="256" r:id="rId3"/><p:sldId id="257" r:id="rId2"/><p:sldId id="258" r:id="rId4"/>'
            "</p:sldIdLst></p:presentation>"
        ),
        "ppt/_rels/presentation.xml.rels": (
            f"<Relationships {REL_NS}>"
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>'
            '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide3.xml"/>'
            "</Relationships>"
        ),
        "ppt/slides/slide2.xml": slide_xml(
            shape("專案進度報告", "ctrTitle"), shape("示範專案\n負責人：吳思妤"), shape("2", "sldNum")
        ),
        "ppt/slides/slide1.xml": slide_xml(
            shape("稽核日誌規劃", "title"), table_frame([["項目", "期限"], ["留存期限", "一年"]])
        ),
        "ppt/slides/_rels/slide1.xml.rels": (
            f"<Relationships {REL_NS}>"
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/>'
            "</Relationships>"
        ),
        "ppt/notesSlides/notesSlide1.xml": slide_xml(
            shape("投影片縮圖", "sldImg"), shape("記得請法務部確認", "body"), shape("2", "sldNum")
        ),
        "ppt/slides/slide3.xml": slide_xml(shape("備用頁", "title"), hidden=True),
    }
    members.update(extra_members or {})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def build_docx() -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph("決議：採用 A 方案")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "事項"
    table.cell(0, 1).text = "負責人"
    table.cell(1, 0).text = "權限矩陣完整版"
    table.cell(1, 1).text = "吳思妤"
    document.add_paragraph("下次會議 11/12")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def build_pdf(pages) -> bytes:
    """產生一個有文字層的最小 PDF（不依賴任何 PDF 套件）：用 Type0／Identity-H 字型加上
    ToUnicode 對照表，所以中文與英文都能被文字擷取正確讀出。pages 是每頁的行清單。"""
    chars = sorted({c for page in pages for line in page for c in line})
    cid = {c: index + 1 for index, c in enumerate(chars)}
    blocks = []
    for start in range(0, len(chars), 100):
        group = chars[start:start + 100]
        entries = "\n".join(f"<{cid[c]:04X}> <{ord(c):04X}>" for c in group)
        blocks.append(f"{len(group)} beginbfchar\n{entries}\nendbfchar")
    cmap = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Adobe-Identity-UCS def /CMapType 2 def\n1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        + "\n".join(blocks) + "\nendcmap CMapName currentdict /CMap defineresource pop end end"
    )
    objects: dict[int, bytes] = {}
    page_ids = [6 + 2 * index for index in range(len(pages))]
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(f'{pid} 0 R' for pid in page_ids)}] /Count {len(pages)} >>".encode()
    objects[3] = b"<< /Type /Font /Subtype /Type0 /BaseFont /TestFont /Encoding /Identity-H /DescendantFonts [4 0 R] /ToUnicode 5 0 R >>"
    objects[4] = b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /TestFont /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 1000 >>"
    cmap_bytes = cmap.encode()
    objects[5] = b"<< /Length %d >>\nstream\n" % len(cmap_bytes) + cmap_bytes + b"\nendstream"
    for index, lines in enumerate(pages):
        parts = ["BT /F1 12 Tf 50 750 Td"]
        for number, line in enumerate(lines):
            if number:
                parts.append("0 -20 Td")
            parts.append("<" + "".join(f"{cid[c]:04X}" for c in line) + "> Tj")
        parts.append("ET")
        content = "\n".join(parts).encode()
        content_id = page_ids[index] + 1
        objects[content_id] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
        objects[page_ids[index]] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 3 0 R >> >> >>"
        ).encode()
    output = io.BytesIO()
    output.write(b"%PDF-1.4\n")
    offsets = {}
    for number in sorted(objects):
        offsets[number] = output.tell()
        output.write(f"{number} 0 obj\n".encode() + objects[number] + b"\nendobj\n")
    xref_at = output.tell()
    size = max(objects) + 1
    output.write(f"xref\n0 {size}\n".encode() + b"0000000000 65535 f \n")
    for number in range(1, size):
        output.write(f"{offsets[number]:010d} 00000 n \n".encode())
    output.write(f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n".encode())
    return output.getvalue()


HAS_PYPDF = importlib.util.find_spec("pypdf") is not None
needs_pypdf = unittest.skipUnless(HAS_PYPDF, "需要 pypdf（讀取 PDF）")


class ParseSlidesTests(unittest.TestCase):
    def test_slides_follow_presentation_order_and_skip_layout_and_hidden(self):
        parsed = ref.parse_reference_attachment("簡報.pptx", build_pptx(), "slides")

        self.assertEqual([slide["title"] for slide in parsed["slides"]], ["專案進度報告", "稽核日誌規劃"])
        self.assertEqual([slide["index"] for slide in parsed["slides"]], [1, 2])
        self.assertEqual(parsed["slides"][0]["body"], ["示範專案", "負責人：吳思妤"])
        self.assertEqual(parsed["slides"][1]["body"], ["項目 | 期限", "留存期限 | 一年"])
        self.assertEqual(parsed["slides"][1]["notes"], ["記得請法務部確認"])
        self.assertNotIn("備用頁", parsed["text"])
        self.assertNotIn("投影片縮圖", parsed["text"])
        self.assertIn("[第 2 頁] 稽核日誌規劃", parsed["text"])
        self.assertIn("備忘稿：記得請法務部確認", parsed["text"])

    def test_damaged_or_tampered_pptx_is_rejected_with_plain_message(self):
        with self.assertRaises(ref.ReferenceAttachmentError) as damaged:
            ref.parse_reference_attachment("壞掉.pptx", b"not a zip file", "slides")
        self.assertIn("無法讀取「壞掉.pptx」", str(damaged.exception))

        tampered = build_pptx({"ppt/slides/slide1.xml": '<!DOCTYPE x [<!ENTITY a "aaaa">]><p:sld/>'})
        with self.assertRaises(ref.ReferenceAttachmentError) as rejected:
            ref.parse_reference_attachment("被改過.pptx", tampered, "slides")
        self.assertIn("無法讀取「被改過.pptx」", str(rejected.exception))

    def test_slides_without_text_are_not_an_error(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("ppt/presentation.xml", f"<p:presentation {NS}/>")
            archive.writestr("ppt/slides/slide1.xml", slide_xml())
        parsed = ref.parse_reference_attachment("只有圖.pptx", buffer.getvalue(), "slides")
        self.assertEqual(parsed["text"], "")


class ParseNotesTests(unittest.TestCase):
    def test_docx_keeps_paragraph_and_table_order(self):
        parsed = ref.parse_reference_attachment("筆記.docx", build_docx(), "notes")
        self.assertEqual(
            parsed["text"].split("\n"),
            ["決議：採用 A 方案", "事項 | 負責人", "權限矩陣完整版 | 吳思妤", "下次會議 11/12"],
        )

    def test_plain_text_encodings(self):
        text = "吳思妤負責權限矩陣"
        for data in (text.encode("utf-8"), text.encode("utf-8-sig"), text.encode("cp950"), text.encode("utf-16")):
            self.assertEqual(ref.parse_reference_attachment("筆記.txt", data, "notes")["text"], text)

    def test_binary_and_wrong_formats_are_rejected(self):
        with self.assertRaises(ref.ReferenceAttachmentError):
            ref.parse_reference_attachment("筆記.txt", b"\x89PNG\x00\x00", "notes")
        with self.assertRaises(ref.ReferenceAttachmentError) as old_ppt:
            ref.validate_reference_filename("舊簡報.ppt", "slides")
        self.assertIn("另存為 .pptx", str(old_ppt.exception))
        with self.assertRaises(ref.ReferenceAttachmentError) as unsupported:
            ref.validate_reference_filename("照片.jpg", "notes")
        self.assertIn("TXT、MD、DOCX 或 PDF", str(unsupported.exception))
        ref.validate_reference_filename("資料.PDF", "notes")             # PDF 兩邊都收（副檔名不分大小寫）
        ref.validate_reference_filename("資料.pdf", "slides")
        with self.assertRaises(ref.ReferenceAttachmentError):
            ref.validate_reference_filename("簡報.pptx", "notes")


def sample_material():
    slides = ref.parse_reference_attachment("簡報.pptx", build_pptx(), "slides")
    notes = ref.parse_reference_attachment(
        "筆記.txt",
        "決議：權限矩陣由吳思妤在十月二十日前完成\n午餐便當訂購\n稽核日誌保留一年，法務部確認".encode(),
        "notes",
    )
    empty = {"filename": "只有圖.pptx", "kind": "slides", "text": "", "slides": [], "slide_count": 3}
    return ref.build_reference_material([slides, notes, empty])


class MaterialAndContextTests(unittest.TestCase):
    def test_material_summary_has_no_full_text(self):
        material = sample_material()
        self.assertEqual(material["agenda"], ["專案進度報告", "稽核日誌規劃"])
        self.assertEqual([item["has_text"] for item in material["files"]], [True, True, False])
        summary = json.loads(ref.dumps_summary(material))
        self.assertEqual(set(summary), {"files", "agenda", "terms"})
        self.assertNotIn("午餐便當", json.dumps(summary, ensure_ascii=False))

    def test_terms_must_appear_verbatim_in_attachments(self):
        material = sample_material()
        terms = ref.parse_reference_terms(
            {
                "people": ["吳思妤", "「吳思妤」", "王小明", "葉"],
                "organizations": ["法務部"],
                "projects": ["示範專案", 123],
                "terms": ["權限矩陣", "稽核日誌", "ISO 27001"],
            },
            material,
        )
        self.assertEqual(terms, {
            "people": ["吳思妤"],
            "organizations": ["法務部"],
            "projects": ["示範專案"],
            "terms": ["權限矩陣", "稽核日誌"],
        })
        self.assertEqual(ref.parse_reference_terms("not json", material), {key: [] for key, _ in ref.TERM_CATEGORIES})

    def test_cleaning_context_only_carries_terms_and_agenda(self):
        material = sample_material()
        self.assertIn("專案進度報告", ref.reference_context_for_cleaning(material))
        material["terms"] = {"people": ["吳思妤"]}
        block = ref.reference_context_for_cleaning(material)
        self.assertIn("- 人名：吳思妤", block)
        self.assertNotIn("午餐便當", block)
        self.assertEqual(ref.reference_context_for_cleaning(None), "")
        self.assertEqual(ref.reference_context_for_cleaning(ref.build_reference_material([])), "")

    def test_chunk_context_keeps_only_relevant_notes_when_over_budget(self):
        notes_lines = [f"第{i}項 午餐便當訂購與其他閒聊內容補充說明" for i in range(80)]
        notes_lines.insert(40, "決議：權限矩陣由吳思妤在十月二十日前完成")
        material = ref.build_reference_material([
            {"filename": "筆記.txt", "kind": "notes", "text": "\n".join(notes_lines), "slides": []}
        ])
        block = ref.reference_context_for_chunk(material, "[00:01:00] 權限矩陣的部分請吳思妤在十月二十日前完成")
        self.assertIn("決議：權限矩陣由吳思妤在十月二十日前完成", block)
        self.assertLess(block.count("午餐便當"), 80)
        self.assertIn("只出現在簡報的內容不得列為決議或待辦", block)

    def test_summary_context_and_grounding_rules(self):
        block = ref.reference_context_for_summary(sample_material(), "逐字稿")
        self.assertIn("## 現場筆記", block)
        self.assertIn("## 簡報內容", block)
        self.assertIn("正式會議紀錄不要標註資料來源", block)
        self.assertIn("不得自行選擇其中一方", block)
        self.assertEqual(ref.append_reference_context("背景", ""), "背景")

    def test_select_relevant_lines_preserves_order(self):
        text = "\n".join(["甲乙丙丁戊己庚", "權限矩陣完成", "無關內容一二三四五六七八九十", "稽核日誌確認"] * 10)
        selected = ref.select_relevant_lines(text, "權限矩陣與稽核日誌", 40)
        self.assertTrue(selected)
        self.assertLessEqual(len(selected), 40)
        self.assertNotIn("無關內容", selected)


class KnowledgeCandidateTests(unittest.TestCase):
    def test_only_terms_mentioned_in_transcript_become_candidates(self):
        material = sample_material()
        material["terms"] = {"people": ["吳思妤"], "organizations": ["法務部"], "terms": ["稽核日誌"]}
        chunks = ["[00:00:01] 第一段沒有提到", "[00:05:00] 稽核日誌的留存期限，請吳思妤確認"]
        candidates = ref.build_reference_knowledge_candidates(material, chunks)

        self.assertEqual(set(candidates), {"people_candidates", "glossary_candidates"})
        person = candidates["people_candidates"][0]
        self.assertEqual(person["name"], "吳思妤")
        self.assertEqual(person["source_chunks"], ["chunk_002"])
        self.assertIn("請吳思妤確認", person["source_evidence"][0])
        self.assertIs(person["accepted"], False)
        self.assertIn("筆記.txt", person["description"])
        self.assertEqual(candidates["glossary_candidates"][0]["term"], "稽核日誌")

    def test_merge_skips_titles_the_llm_already_proposed(self):
        base = {"people_candidates": [{"name": "吳思妤", "description": "LLM"}], "glossary_candidates": []}
        extra = {"people_candidates": [{"name": "吳思妤"}, {"name": "鄭柏安"}], "glossary_candidates": [{"term": "稽核日誌"}]}
        merged = ref.merge_knowledge_candidates(base, extra)
        self.assertEqual([item["name"] for item in merged["people_candidates"]], ["吳思妤", "鄭柏安"])
        self.assertEqual(merged["people_candidates"][0]["description"], "LLM")
        self.assertEqual(len(merged["glossary_candidates"]), 1)

    def test_load_reference_summary(self):
        with tempfile.TemporaryDirectory() as results_dir:
            self.assertIsNone(ref.load_reference_summary(results_dir))
            Path(results_dir, "reference_material.json").write_text(ref.dumps_summary(sample_material()), encoding="utf-8")
            summary = ref.load_reference_summary(results_dir)
            self.assertEqual(len(summary["files"]), 3)
            self.assertEqual(summary["terms"]["people"], [])
            Path(results_dir, "reference_material.json").write_text("{broken", encoding="utf-8")
            self.assertIsNone(ref.load_reference_summary(results_dir))


class AttachmentRetentionTests(unittest.TestCase):
    def setUp(self):
        # retention.py 寫稽核紀錄時會 import admin_audit_logger；換成記憶體版本，
        # 不寫到專案目錄底下的 admin_audit.log。
        self.audit = []
        fake_logger = types.ModuleType("admin_audit_logger")
        fake_logger.log = lambda actor, action, detail: self.audit.append((action, detail))
        self._saved_logger = sys.modules.get("admin_audit_logger")
        sys.modules["admin_audit_logger"] = fake_logger
        spec = importlib.util.spec_from_file_location("retention_under_test", MEETING_DIR / "retention.py")
        self.retention = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.retention)

    def tearDown(self):
        if self._saved_logger is None:
            sys.modules.pop("admin_audit_logger", None)
        else:
            sys.modules["admin_audit_logger"] = self._saved_logger

    def make_run(self, root, run_id, age_days):
        run_dir = Path(root, run_id)
        Path(run_dir, "results").mkdir(parents=True)
        Path(run_dir, "results", "reference_material.json").write_text("{}", encoding="utf-8")
        attachments = Path(run_dir, "attachments")
        attachments.mkdir()
        Path(attachments, "01_筆記.txt").write_text("內容", encoding="utf-8")
        Path(run_dir, "audio.m4a").write_bytes(b"audio")
        old = time.time() - age_days * 86400
        for path in (Path(run_dir, "audio.m4a"), attachments):
            os.utime(path, (old, old))
        return run_dir

    def test_expired_attachments_are_removed_but_results_kept(self):
        with tempfile.TemporaryDirectory() as root:
            old_run = self.make_run(root, "old", self.retention.AUDIO_RETENTION_DAYS + 1)
            new_run = self.make_run(root, "new", 1)
            self.retention.purge_expired_attachments(root)

            self.assertFalse(Path(old_run, "attachments").exists())
            self.assertTrue(Path(old_run, "results", "reference_material.json").exists())
            self.assertTrue(Path(new_run, "attachments").exists())
            self.assertEqual(len(self.audit), 1)

    def test_expired_final_submissions_are_removed_but_the_status_record_stays(self):
        with tempfile.TemporaryDirectory() as root:
            run_dir = self.make_run(root, "old", self.retention.AUDIO_RETENTION_DAYS + 1)
            final_dir = Path(run_dir, "final_minutes")
            final_dir.mkdir()
            Path(final_dir, "最終版.docx").write_bytes(b"docx")
            Path(run_dir, "final_submission.json").write_text('{"state": "learned"}', encoding="utf-8")
            old = time.time() - (self.retention.AUDIO_RETENTION_DAYS + 1) * 86400
            os.utime(final_dir, (old, old))
            recent = self.make_run(root, "new", 1)
            recent_final = Path(recent, "final_minutes")
            recent_final.mkdir()
            self.retention.purge_expired_attachments(root)

            self.assertFalse(final_dir.exists())
            self.assertTrue(Path(run_dir, "final_submission.json").exists())     # 狀態紀錄與學到的通則不受影響
            self.assertTrue(recent_final.exists())

    def test_disk_pressure_eviction_removes_same_run_attachments(self):
        with tempfile.TemporaryDirectory() as root:
            run_history = Path(root, "run_history")
            uploads = Path(root, "uploads")
            uploads.mkdir()
            run_dir = self.make_run(run_history, "busy", 3)
            usage = iter([95.0, 95.0, 50.0])
            self.retention.get_disk_usage = lambda path: {"percent_used": next(usage, 50.0)}
            self.retention.evict_old_audio_under_pressure(str(uploads), str(run_history), root)

            self.assertFalse(Path(run_dir, "audio.m4a").exists())
            self.assertFalse(Path(run_dir, "attachments").exists())
            self.assertTrue(Path(run_dir, "results").exists())


@needs_pypdf
class ParsePdfTests(unittest.TestCase):
    def test_notes_pdf_text_is_extracted_and_tidied(self):
        pdf = build_pdf([
            ["會 議 紀 錄", "決 議：權 限 矩 陣 由 葉 芷 涵 完 成", "Use SQL for reports", "1"],
            ["下 週 再 議", "第 2 頁", "- 2 -"],
        ])
        parsed = ref.parse_reference_attachment("筆記.pdf", pdf, "notes")
        self.assertEqual(parsed["text"].split("\n"), [
            "會議紀錄", "決議：權限矩陣由吳思妤完成", "Use SQL for reports", "", "下週再議",
        ])
        self.assertEqual((parsed["kind"], parsed["slides"], parsed["slide_count"]), ("notes", [], 0))

    def test_slides_pdf_pages_become_slides_with_titles(self):
        pages = [[f"議題{i}：規劃", f"內容 {i}", "示範科技 內部資料", str(i)] for i in range(1, 6)]
        parsed = ref.parse_reference_attachment("簡報.pdf", build_pdf(pages), "slides")
        self.assertEqual(parsed["slide_count"], 5)
        self.assertEqual([slide["title"] for slide in parsed["slides"]], [f"議題{i}：規劃" for i in range(1, 6)])
        self.assertEqual(parsed["slides"][1]["body"], ["內容 2"])
        self.assertNotIn("示範科技 內部資料", parsed["text"])           # 每頁重複的頁尾去掉
        self.assertIn("[第 2 頁] 議題2：規劃", parsed["text"])
        material = ref.build_reference_material([parsed])
        self.assertEqual(material["agenda"], [f"議題{i}：規劃" for i in range(1, 6)])

    def test_numbered_titles_are_not_mistaken_for_repeated_headers(self):
        pages = [[f"步驟 {i}", f"說明 {i}", "頁尾文字"] for i in range(1, 7)]
        parsed = ref.parse_reference_attachment("簡報.pdf", build_pdf(pages), "slides")
        self.assertEqual([slide["title"] for slide in parsed["slides"]], [f"步驟 {i}" for i in range(1, 7)])
        self.assertNotIn("頁尾文字", parsed["text"])

    def test_repeated_lines_are_kept_when_there_are_too_few_pages_to_tell(self):
        parsed = ref.parse_reference_attachment("兩頁.pdf", build_pdf([["標題一", "重複的一行"], ["標題二", "重複的一行"]]), "notes")
        self.assertEqual(parsed["text"].count("重複的一行"), 2)

    def test_long_first_line_is_not_a_title(self):
        long_line = "這是一段很長的說明文字" * 8
        parsed = ref.parse_reference_attachment("簡報.pdf", build_pdf([[long_line, "第二行"]]), "slides")
        self.assertEqual(parsed["slides"][0]["title"], "")
        self.assertEqual(parsed["slides"][0]["body"], [long_line, "第二行"])

    def test_pdf_without_text_is_not_an_error(self):
        parsed = ref.parse_reference_attachment("掃描.pdf", build_pdf([[], []]), "notes")
        self.assertEqual((parsed["text"], parsed["chars"]), ("", 0))
        slides = ref.parse_reference_attachment("掃描.pdf", build_pdf([[], []]), "slides")
        self.assertEqual((slides["text"], slides["slide_count"]), ("", 2))

    def test_content_decides_the_format_not_the_extension(self):
        pdf = build_pdf([["收到的 PDF 內容"]])
        for name in ("memo.md", "memo.txt", "memo.docx"):                     # 把 PDF 取成別的副檔名
            self.assertIn("收到的PDF內容", ref.parse_reference_attachment(name, pdf, "notes")["text"].replace(" ", ""), name)
        self.assertEqual(ref.sniff_format(pdf), "pdf")
        self.assertEqual(ref.sniff_format(b"\x00\x00%PDF-1.7 junk"), "pdf")      # 開頭有雜訊也算（規格允許前 1024 位元組內）
        self.assertEqual(ref.sniff_format(build_docx()), "zip")

    def test_docx_saved_with_a_text_extension_is_read_as_docx(self):
        parsed = ref.parse_reference_attachment("筆記.md", build_docx(), "notes")
        self.assertIn("決議：採用 A 方案", parsed["text"])

    def test_extension_pdf_but_not_a_pdf(self):
        for kind in ("notes", "slides"):
            with self.assertRaises(ref.ReferenceAttachmentError) as raised:
                ref.parse_reference_attachment("假的.pdf", b"just some text, not a pdf", kind)
            self.assertIn("無法讀取「假的.pdf」", str(raised.exception))
        truncated = build_pdf([["內容"]])[:120]
        with self.assertRaises(ref.ReferenceAttachmentError) as raised:
            ref.parse_reference_attachment("壞掉.pdf", truncated, "notes")
        self.assertIn("無法讀取「壞掉.pdf」", str(raised.exception))

    def test_password_protected_pdf_is_rejected_but_empty_password_is_fine(self):
        from pypdf import PdfWriter

        def encrypted(user_password):
            writer = PdfWriter()
            writer.add_blank_page(200, 200)
            try:
                writer.encrypt(user_password, owner_password="owner", algorithm="RC4-128")
            except Exception as exc:              # 這個版本的 pypdf 不允許產生 RC4 加密檔
                self.skipTest(f"無法產生加密 PDF：{exc}")
            buffer = io.BytesIO()
            writer.write(buffer)
            return buffer.getvalue()

        with self.assertRaises(ref.ReferenceAttachmentError) as raised:
            ref.parse_reference_attachment("加密.pdf", encrypted("secret"), "notes")
        self.assertIn("受密碼保護", str(raised.exception))
        self.assertEqual(ref.parse_reference_attachment("只有編輯保護.pdf", encrypted(""), "notes")["text"], "")

    def test_page_limit(self):
        original = ref.PDF_MAX_PAGES
        try:
            ref.PDF_MAX_PAGES = 2
            with self.assertRaises(ref.ReferenceAttachmentError) as raised:
                ref.parse_reference_attachment("太長.pdf", build_pdf([["一"], ["二"], ["三"]]), "notes")
            self.assertIn("有 3 頁，超過 2 頁的上限", str(raised.exception))
        finally:
            ref.PDF_MAX_PAGES = original


class PdfWorkerIsolationTests(unittest.TestCase):
    """PDF 在獨立子行程裡讀：卡住、沒裝套件、輸出亂碼都要轉成清楚的訊息，不能影響主程式。"""

    def parse_with_worker(self, worker_code, **overrides):
        saved = {name: getattr(ref, name) for name in ("_PDF_WORKER", *overrides)}
        try:
            ref._PDF_WORKER = worker_code
            for name, value in overrides.items():
                setattr(ref, name, value)
            return ref.parse_reference_attachment("檔案.pdf", b"%PDF-1.4 fake", "notes")
        finally:
            for name, value in saved.items():
                setattr(ref, name, value)

    def test_hanging_parser_is_killed_after_the_timeout(self):
        started = __import__("time").time()
        with self.assertRaises(ref.ReferenceAttachmentError) as raised:
            self.parse_with_worker("import time; time.sleep(30)", PDF_PARSE_TIMEOUT_SECONDS=1)
        self.assertIn("花太久被中止", str(raised.exception))
        self.assertLess(__import__("time").time() - started, 10)

    def test_missing_package_is_reported_for_the_administrator(self):
        with self.assertRaises(ref.ReferenceAttachmentError) as raised:
            self.parse_with_worker('import sys; sys.stdout.write(\'{"error": "missing"}\')')
        self.assertIn("還沒有安裝讀取 PDF 的套件（pypdf）", str(raised.exception))

    def test_crashing_or_garbled_worker_output(self):
        for code in ("raise SystemExit(3)", "print('not json')", "import os; os.abort()"):
            with self.assertRaises(ref.ReferenceAttachmentError, msg=code) as raised:
                self.parse_with_worker(code)
            self.assertIn("無法讀取「檔案.pdf」", str(raised.exception))


class PlainTextEncodingTests(unittest.TestCase):
    def test_utf16_without_bom(self):
        text = "Notes 決議：吳思妤負責 SQL 權限矩陣"      # 含英數字才會有空位元組可以判斷；純中文的無 BOM UTF-16 辨識不出來
        for encoding in ("utf-16-le", "utf-16-be"):
            parsed = ref.parse_reference_attachment("筆記.md", text.encode(encoding), "notes")
            self.assertEqual(parsed["text"], text, encoding)

    def test_other_files_get_a_helpful_message(self):
        cases = [
            (b"\xd0\xcf\x11\xe0" + b"\x00" * 40, "舊版 Office 檔"),
            (b"\x89PNG\r\n\x1a\n" + b"\x00" * 40, "圖片檔"),
            (b"\x01\x02\x00\x00\x00\x03\x04" * 20, "不是純文字檔"),
            (b"\xff\xfe\xfa\xfb\xfc" * 3, "無法辨識"),
        ]
        for data, expected in cases:
            with self.assertRaises(ref.ReferenceAttachmentError, msg=expected) as raised:
                ref.parse_reference_attachment("memo.md", data, "notes")
            self.assertIn(expected, str(raised.exception))
            self.assertIn("memo.md", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
