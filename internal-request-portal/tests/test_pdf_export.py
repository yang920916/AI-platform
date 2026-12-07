"""V2「PDF匯出」：需求單與付費 AI 工具申請單匯出 PDF。

真的用 reportlab 與中文字型產生 PDF（沒有安裝 reportlab 或找不到字型時略過產生檔案的測試，但權限與錯誤處理照測）。
內容檢查在 pdf_export.build 的入口攔下實際要寫進 PDF 的欄位（PDF 本身是壓縮過的字型子集，不能直接比對文字）。
"""

import json
import shutil
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import ai_evaluations
import ai_tools
import app
import notification_client
import pdf_export
import requester_names

try:
    import reportlab  # noqa: F401
    CAN_RENDER = pdf_export.font_path() is not None
except ImportError:
    CAN_RENDER = False

USER = {"username": "E0001", "name": "王小明", "department": "業務部", "email": "e0001@example.invalid", "roles": ["request:user"]}
OTHER_USER = {"username": "E0002", "name": "李小華", "department": "研發部", "roles": ["request:user"]}
ADMIN = {"username": "A0001", "name": "陳主管", "department": "管理部", "roles": ["request:admin"]}
PEOPLE = [{"username": "E0001", "name": "王小明", "department": "業務部", "active": True, "roles": ["request:user"]}]


def day(offset: int) -> str:
    return (date.today() + timedelta(days=offset)).isoformat()


class PdfExportTests(unittest.TestCase):
    def setUp(self):
        self.saved = notification_client.ENABLED
        notification_client.ENABLED = False
        app.DB_PATH = Path(__file__).parent / f"test-{uuid.uuid4().hex}.db"
        app.UPLOAD_DIR = Path(__file__).parent / f"uploads-{uuid.uuid4().hex}"
        app.init_db()
        for target, kwargs in (("legal_names", {"side_effect": lambda: {}}), ("directory", {"return_value": PEOPLE})):
            patcher = patch.object(requester_names, target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        notification_client.ENABLED = self.saved
        app.DB_PATH.unlink(missing_ok=True)
        shutil.rmtree(app.UPLOAD_DIR, ignore_errors=True)

    def request(self, **changes):
        payload = {"title": "出貨提醒自動化", "branch": "idea", "users": "業務部", "problem_categories": "容易忘記",
                   "problem_detail": "每天要手動核對出貨單", "frequency": "每天", "expected_output": "每日提醒清單",
                   "actual_case": "A123 訂單漏出貨", **changes}
        return app.create_submission(payload, [{"filename": "出貨表.txt", "content_type": "text/plain", "content": b"x"}], USER)

    def ai_application(self):
        payload = {
            "email": "e0001@example.invalid", "extension": "", "requested_plan": "Claude Pro", "plan_tier": "", "other_plan": "",
            "plan_url": "", "start_date": day(0), "end_date": day(400), "usage_frequency": "daily", "expected_users": "3",
            "purposes": ["document"], "other_purpose": "", "usage_description": "整理業務文件。", "current_usage": "personal_paid",
            "paid_reasons": ["quota", "other"], "paid_reason_other": "需要團隊共用專案", "expected_benefit": "每週省下 3 小時。",
            "requires_installation": "web", "data_types": ["internal"], "upload_internal_files": "no", "security_agreement": True,
        }
        item = app.ai_write(ai_tools.create_application, payload, USER)
        app.ai_write(ai_tools.review_application, item["id"], {
            "review_result": "partial_approve", "approved_seats": "2", "seat_note": "先給兩席", "review_comment": "同意",
            "approved_plan": "Claude Pro", "actual_usage_method": "web", "vm_result": "unneeded", "application_type": "long"}, ADMIN)
        app.ai_write(ai_tools.change_status, item["id"], {"status": "allocating"}, ADMIN)
        item = app.ai_write(ai_tools.change_status, item["id"], {"status": "closed", "activated_on": day(-3),
                                                                  "closing_note": "已配發公司帳號 2 席"}, ADMIN)
        app.ai_write(ai_evaluations.assign_seat, item["id"], {"username": "E0001"}, ADMIN)
        evaluation = next(e for e in item["evaluations"] if e["status"] == "open")
        return app.ai_write(ai_evaluations.complete_evaluation, item["id"], evaluation["id"], {
            "actual_usage": "low", "quota_shortage": "no", "unmet_needs": "unsure", "result": "keep", "suggested_seats": 2,
            "note": "維持兩席", "internal_note": "供應商要漲價"}, ADMIN)

    def captured(self, render):
        with patch.object(pdf_export, "build", return_value=b"%PDF-captured") as build:
            render()
        return build.call_args.kwargs

    def flatten(self, kwargs) -> str:
        parts = [kwargs["title"], kwargs["number"], *(f"{k}{v}" for k, v in kwargs["meta"])]
        for section in kwargs["sections"]:
            parts.append(section["heading"])
            parts += [f"{k}{v}" for k, v in section.get("rows") or []]
            parts += [f"{e.get('title')}{e.get('time')}{e.get('body', '')}" for e in section.get("entries") or []]
        return "\n".join(str(part) for part in parts)

    # ── 內容 ──

    def test_request_pdf_contains_the_request_messages_files_and_history(self):
        item = self.request()
        app.update_submission(item["id"], {"status": "評估中", "supplement_note": "已收到，評估中"}, ADMIN)
        detail = app.get_submission(item["id"], USER)
        text = self.flatten(self.captured(lambda: pdf_export.request_pdf(detail, "王小明（E0001）")))
        for expected in ("出貨提醒自動化", detail["request_no"], "每天要手動核對出貨單", "A123 訂單漏出貨", "出貨表.txt",
                         "已收到，評估中", "評估中", "溝通紀錄", "處理紀錄"):
            self.assertIn(expected, text)

    def test_applicant_pdf_leaves_out_internal_notes_and_the_people_list(self):
        item = self.ai_application()
        applicant = self.flatten(self.captured(lambda: pdf_export.ai_application_pdf(app.ai_read(ai_tools.get, item["id"], USER), False, "王小明")))
        admin = self.flatten(self.captured(lambda: pdf_export.ai_application_pdf(app.ai_read(ai_tools.get, item["id"], ADMIN), True, "陳主管")))
        for expected in ("目前使用個人付費版本", "需要團隊共用專案", "每週省下 3 小時。", "部分核准", "申請人數3 人", "目前核定席位2 席",
                         "已指派人數1 人", "首次評估：維持現有席位", "維持兩席", "先給兩席", "結案內容已配發公司帳號 2 席", "已結案"):
            self.assertIn(expected, applicant)
            self.assertIn(expected, admin)
        for private in ("供應商要漲價", "實際授權人員", "使用頻率偏低"):
            self.assertNotIn(private, applicant)
            self.assertIn(private, admin)

    # ── 真的產生檔案 ──

    @unittest.skipUnless(CAN_RENDER, "沒有 reportlab 或中文字型，略過產生 PDF 檔")
    def test_pdf_embeds_a_chinese_font_and_long_content_flows_onto_more_pages(self):
        item = self.request(problem_detail="很長的說明。" * 900)
        body = pdf_export.request_pdf(app.get_submission(item["id"], ADMIN), "陳主管（A0001）")
        self.assertTrue(body.startswith(b"%PDF-"))
        self.assertIn(b"/FontFile2", body, "中文字型要內嵌在檔案裡")
        self.assertGreater(body.count(b"/Type /Page\n") or body.count(b"/Type /Page "), 1, "長內容要自動換頁")

    @unittest.skipUnless(CAN_RENDER, "沒有 reportlab 或中文字型，略過產生 PDF 檔")
    def test_http_downloads_follow_the_viewing_permissions(self):
        request = self.request()
        application = self.ai_application()
        owner, stranger, admin = self.serve_as(USER), None, None
        for path, number in ((f"/api/requests/{request['id']}/export.pdf", request["request_no"]),
                             (f"/api/ai/applications/{application['id']}/export.pdf", application["application_no"])):
            status, headers, body = self.call(owner, path)
            self.assertEqual((status, headers["Content-Type"]), (200, "application/pdf"))
            self.assertTrue(body.startswith(b"%PDF-"))
            self.assertIn(f"{number}-{date.today():%Y%m%d}.pdf", headers["Content-Disposition"])
            self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))
        stranger = self.serve_as(OTHER_USER)
        self.assertEqual(self.call(stranger, f"/api/requests/{request['id']}/export.pdf")[0], 404)
        self.assertEqual(self.call(stranger, f"/api/ai/applications/{application['id']}/export.pdf")[0], 404)
        admin = self.serve_as(ADMIN)
        self.assertEqual(self.call(admin, f"/api/ai/applications/{application['id']}/export.pdf")[0], 200)

    def test_missing_font_is_reported_and_the_rest_keeps_working(self):
        application = self.ai_application()
        base = self.serve_as(USER)
        with patch.object(pdf_export, "_font_ready", False), patch.object(pdf_export, "font_path", return_value=None):
            status, _, body = self.call(base, f"/api/ai/applications/{application['id']}/export.pdf")
        self.assertEqual(status, 503)
        self.assertRegex(json.loads(body)["error"], "中文字型|reportlab")
        self.assertEqual(self.call(base, f"/api/ai/applications/{application['id']}")[0], 200)

    # ── HTTP ──

    def serve_as(self, user):
        patcher = patch.object(app, "current_user", return_value=user)
        patcher.start()
        self.addCleanup(patcher.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return f"http://127.0.0.1:{server.server_address[1]}"

    def call(self, base, path):
        try:
            with urllib.request.urlopen(f"{base}{path}") as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()


if __name__ == "__main__":
    unittest.main()
