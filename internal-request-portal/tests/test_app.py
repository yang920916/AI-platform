import re
import shutil
import subprocess
import threading
import json
import unittest
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import app
import notification_client
import requester_names

USER = {"username": "E0001", "name": "王小明", "department": "業務部", "roles": ["request:user"]}
OTHER_USER = {"username": "E0002", "name": "李小華", "department": "管理部", "roles": ["request:user"]}
ADMIN = {"username": "A0001", "name": "管理員", "department": "管理部", "roles": ["request:admin"]}


class RequestSystemTests(unittest.TestCase):
    def setUp(self):
        self.notifications_enabled = notification_client.ENABLED
        notification_client.ENABLED = False
        app.DB_PATH = Path(__file__).parent / f"test-{uuid.uuid4().hex}.db"
        app.UPLOAD_DIR = Path(__file__).parent / f"uploads-{uuid.uuid4().hex}"
        app.init_db()
        self.legal_names = {}
        names_patch = patch.object(requester_names, "legal_names", side_effect=lambda: self.legal_names)
        names_patch.start()
        self.addCleanup(names_patch.stop)

    def tearDown(self):
        notification_client.ENABLED = self.notifications_enabled
        app.DB_PATH.unlink(missing_ok=True)
        if app.UPLOAD_DIR.exists():
            for file in app.UPLOAD_DIR.rglob("*"):
                if file.is_file(): file.unlink()
            for folder in sorted(app.UPLOAD_DIR.rglob("*"), reverse=True):
                if folder.is_dir(): folder.rmdir()
            app.UPLOAD_DIR.rmdir()

    def idea(self):
        return {"title":"出貨提醒","requester":"王小明","department":"業務部","branch":"idea","users":"業務、生管","current_process":"每天匯出 ERP 訂單","problem_categories":"容易忘記","problem_detail":"容易忘記追蹤","frequency":"每天","expected_output":"到期前自動提醒","actual_case":"A123 訂單曾延誤","input_sources":"ERP、Excel","priority":"高"}

    def test_create_idea_and_stats(self):
        item=app.create_submission(self.idea(),[],USER)
        self.assertEqual(item["request_no"],f"REQ-{datetime.now().year}-0001")
        self.assertEqual(item["status"],"已送出")
        self.assertEqual(item["requester_username"], "E0001")
        self.assertEqual(app.get_stats(USER)["submitted"],1)

    def test_idea_no_longer_requires_process_flow(self):
        payload = self.idea()
        self.assertNotIn("process_flow", payload)
        item = app.create_submission(payload, [], USER)
        self.assertEqual(item["process_flow"], "")

    def test_legacy_process_flow_is_still_returned(self):
        item = app.create_submission({**self.idea(), "process_flow": "ERP → Excel → Email"}, [], USER)
        self.assertEqual(app.get_submission(item["id"], ADMIN)["process_flow"], "ERP → Excel → Email")

    def test_create_dispatches_central_admin_notification(self):
        with patch.object(notification_client, "dispatch") as dispatch:
            item = app.create_submission(self.idea(), [], USER)
        self.assertEqual(dispatch.call_args.args[0], notification_client.notify_request_created)
        self.assertEqual(dispatch.call_args.args[1]["id"], item["id"])

    def test_attachment_is_saved(self):
        item=app.create_submission(self.idea(),[{"filename":"sample.xlsx","content_type":"application/octet-stream","content":b"demo"}],USER)
        self.assertEqual(item["attachments"][0]["original_name"],"sample.xlsx")

    def test_return_for_supplement_creates_notification(self):
        item=app.create_submission(self.idea(),[],USER)
        updated=app.update_submission(item["id"],{"status":"待補資料","supplement_note":"請補 Excel 範例"},ADMIN)
        self.assertEqual(updated["status"],"待補資料")
        self.assertEqual(app.get_notifications(USER)[0]["is_read"],0)
        self.assertEqual(app.get_notifications(ADMIN), [])
        self.assertFalse(app.mark_notification_read(app.get_notifications(USER)[0]["id"], ADMIN))

    def test_status_change_dispatches_central_notification(self):
        item = app.create_submission(self.idea(), [], USER)
        with patch.object(notification_client, "dispatch") as dispatch:
            app.update_submission(item["id"], {"status": "評估中"}, ADMIN)
        self.assertEqual(dispatch.call_args.args[0], notification_client.notify_status_changed)
        self.assertEqual(dispatch.call_args.args[1]["request_no"], item["request_no"])

    def test_requester_can_read_admin_reply_for_any_status(self):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "排在十月第二週"}, ADMIN)
        self.assertEqual(app.get_submission(item["id"], USER)["supplement_note"], "排在十月第二週")
        self.assertEqual(app.list_submissions({}, USER)[0]["supplement_note"], "排在十月第二週")
        self.assertIsNone(app.get_submission(item["id"], OTHER_USER))

    def test_reply_goes_into_the_conversation_and_notifies_requester(self):
        item = app.create_submission(self.idea(), [], USER)
        with patch.object(notification_client, "dispatch") as dispatch:
            updated = app.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "排在十月第二週"}, ADMIN)
        self.assertIn("狀態更新：已送出 → 已列入排程，並回覆提報人", [h["detail"] for h in updated["history"]])
        self.assertEqual([(m["author_role"], m["body"]) for m in updated["messages"]], [("admin", "排在十月第二週")])
        self.assertIn("排在十月第二週", app.get_notifications(USER)[0]["message"])
        self.assertEqual(dispatch.call_args.args[4], "排在十月第二週")

    def test_adding_a_reply_without_changing_status_still_notifies_requester(self):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "排在十月第二週"}, ADMIN)
        with patch.object(notification_client, "dispatch") as dispatch:
            updated = app.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "補充：預計十一月上線"}, ADMIN)
        self.assertEqual(updated["history"][0]["detail"], "管理部已回覆提報人")
        self.assertEqual([m["body"] for m in updated["messages"]], ["排在十月第二週", "補充：預計十一月上線"])
        notice = app.get_notifications(USER)[0]
        self.assertEqual(notice["title"], "管理部已回覆")
        self.assertIn("補充：預計十一月上線", notice["message"])
        self.assertEqual(dispatch.call_args.args[0], notification_client.notify_status_changed)
        self.assertEqual(dispatch.call_args.args[4], "補充：預計十一月上線")

    def test_resaving_the_same_reply_does_not_notify_again(self):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "排在十月第二週"}, ADMIN)
        before = len(app.get_notifications(USER))
        with patch.object(notification_client, "dispatch") as dispatch:
            app.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "排在十月第二週", "owner_unit": "管理部"}, ADMIN)
        dispatch.assert_not_called()
        self.assertEqual(len(app.get_notifications(USER)), before)

    def test_status_change_does_not_resend_an_unchanged_reply(self):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": "評估中", "supplement_note": "先評估可行性"}, ADMIN)
        with patch.object(notification_client, "dispatch") as dispatch:
            app.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "先評估可行性"}, ADMIN)
        self.assertEqual(dispatch.call_args.args[4], "")
        self.assertNotIn("先評估可行性", app.get_notifications(USER)[0]["message"])

    def test_requester_cannot_write_the_admin_reply(self):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": "待補資料", "supplement_note": "請補資料"}, ADMIN)
        with self.assertRaises(PermissionError):
            app.update_submission(item["id"], {"status": "已送出", "supplement_response": "已補", "supplement_note": "管理部說可以了"}, USER)

    def test_supplement_dispatches_admin_notification(self):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": "待補資料", "supplement_note": "請補資料"}, ADMIN)
        with patch.object(notification_client, "dispatch") as dispatch:
            app.update_submission(
                item["id"],
                {"status": "已送出", "supplement_response": "已補"},
                USER,
            )
        self.assertEqual(dispatch.call_args.args[0], notification_client.notify_supplement_completed)

    def test_every_status_change_creates_notification(self):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": "評估中"}, ADMIN)
        notice = app.get_notifications(USER)[0]
        self.assertEqual(notice["title"], "需求狀態已更新")
        self.assertIn("已送出 → 評估中", notice["message"])

    def test_supplement_response_is_required_and_preserved(self):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": "待補資料", "supplement_note": "請說明例外流程"}, ADMIN)
        with self.assertRaisesRegex(ValueError, "補件說明"):
            app.update_submission(item["id"], {"status": "已送出"}, USER)
        updated = app.update_submission(item["id"], {"status": "已送出", "supplement_response": "例外訂單由主管人工覆核"}, USER)
        self.assertEqual(updated["supplement_responses"][0]["response"], "例外訂單由主管人工覆核")
        self.assertEqual(updated["history"][0]["detail"], "提報人已完成補件並重新送出")
        self.assertEqual([(m["author_role"], m["body"]) for m in updated["messages"]],
                         [("admin", "請說明例外流程"), ("user", "例外訂單由主管人工覆核")])

    def test_prototype_requires_project_details(self):
        payload=self.idea();payload["branch"]="prototype"
        with self.assertRaises(ValueError): app.create_submission(payload,[],USER)

    def test_user_only_sees_owned_requests(self):
        own = app.create_submission(self.idea(), [], USER)
        app.create_submission({**self.idea(), "title": "其他人的需求"}, [], OTHER_USER)
        self.assertEqual([item["id"] for item in app.list_submissions({}, USER)], [own["id"]])
        self.assertIsNone(app.get_submission(own["id"], OTHER_USER))
        self.assertEqual(len(app.list_submissions({}, ADMIN)), 2)

    def test_user_cannot_perform_admin_update(self):
        item = app.create_submission(self.idea(), [], USER)
        with self.assertRaises(PermissionError):
            app.update_submission(item["id"], {"status": "評估中"}, USER)

    def test_requester_identity_comes_from_iam_session(self):
        payload = {**self.idea(), "requester": "偽造姓名", "department": "偽造部門"}
        item = app.create_submission(payload, [], USER)
        self.assertEqual(item["requester"], USER["name"])
        self.assertEqual(item["department"], USER["department"])

    def test_admin_views_show_legal_name_even_for_requests_stored_with_nickname(self):
        item = app.create_submission({**self.idea(), "requester": "阿需"}, [], {**USER, "name": "阿需"})
        self.assertEqual(item["requester"], "阿需")
        self.legal_names = {"E0001": "王小明"}
        self.assertEqual(app.get_submission(item["id"], ADMIN)["requester"], "王小明")
        self.assertEqual(app.list_submissions({}, ADMIN)[0]["requester"], "王小明")
        self.assertEqual(app.list_submissions({}, USER)[0]["requester"], "王小明")

    def test_requester_falls_back_to_stored_name_when_iam_has_no_match(self):
        item = app.create_submission(self.idea(), [], USER)
        self.assertEqual(app.list_submissions({}, ADMIN)[0]["requester"], item["requester"])

    def test_search_matches_legal_name_of_requests_stored_with_nickname(self):
        app.create_submission(self.idea(), [], {**USER, "name": "阿需"})
        app.create_submission({**self.idea(), "title": "其他需求"}, [], OTHER_USER)
        self.legal_names = {"E0001": "王小明", "E0002": "李小華"}
        found = app.list_submissions({"search": ["小明"]}, ADMIN)
        self.assertEqual([item["requester_username"] for item in found], ["E0001"])
        self.assertEqual(app.list_submissions({"search": ["不存在"]}, ADMIN), [])

    def test_repository_url_rejects_non_http_scheme(self):
        payload = {**self.idea(), "github_url": "javascript:alert(1)"}
        with self.assertRaisesRegex(ValueError, "http 或 https"):
            app.create_submission(payload, [], USER)

    def test_multipart_payload_is_not_treated_as_attachment(self):
        boundary = "test-boundary"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload\"; filename=\"payload.json\"\r\n"
            "Content-Type: application/json\r\n\r\n"
            '{"title":"出貨提醒"}'
            f"\r\n--{boundary}--\r\n"
        ).encode()
        payload, files = app.parse_multipart({"Content-Type": f"multipart/form-data; boundary={boundary}"}, body)
        self.assertEqual(payload["title"], "出貨提醒")
        self.assertEqual(files, [])

    def test_other_problem_requires_description(self):
        payload = self.idea()
        payload["problem_categories"] = "其他"
        payload["problem_detail"] = ""
        with self.assertRaisesRegex(ValueError, "問題補充說明"):
            app.create_submission(payload, [], USER)


    # ── 提報者回覆管理部（文字＋附件） ──────────────────────────────────

    def replied_request(self, status="已列入排程"):
        item = app.create_submission(self.idea(), [], USER)
        app.update_submission(item["id"], {"status": status, "supplement_note": "請再提供訂單範例"}, ADMIN)
        return item["id"]

    def test_requester_reply_with_files_hangs_off_its_own_message(self):
        request_id = self.replied_request()
        shot = {"filename": "畫面.png", "content_type": "image/png", "content": b"\x89PNG"}
        with patch.object(notification_client, "dispatch") as dispatch:
            item = app.add_reply(request_id, {"body": "  範例如附  "}, [shot], USER)
        reply = item["messages"][-1]
        self.assertEqual((reply["author_role"], reply["author_name"], reply["body"]), ("user", "王小明", "範例如附"))
        self.assertEqual([(a["original_name"], a["previewable"]) for a in reply["attachments"]], [("畫面.png", True)])
        self.assertEqual(item["attachments"], [], "回覆的附件掛在訊息上，不混進需求本身的附件")
        self.assertEqual(item["status"], "已列入排程", "回覆不改變需求狀態")
        self.assertEqual(item["history"][0]["detail"], "提報人已回覆，附 1 個檔案")
        self.assertEqual(dispatch.call_args.args[0], notification_client.notify_requester_replied)
        self.assertEqual(dispatch.call_args.args[3:], (reply["id"], "範例如附", 1))
        self.assertEqual([m["author_role"] for m in app.get_submission(request_id, ADMIN)["messages"]], ["admin", "user"])

    def test_requester_can_reply_again_and_again(self):
        request_id = self.replied_request()
        app.add_reply(request_id, {"body": "第一次"}, [], USER)
        item = app.add_reply(request_id, {"body": "第二次"}, [], USER)
        self.assertEqual([m["body"] for m in item["messages"]], ["請再提供訂單範例", "第一次", "第二次"])

    def test_resaving_a_supplement_request_without_a_new_note_stays_quiet(self):
        request_id = self.replied_request(status="待補資料")
        before = len(app.get_notifications(USER))
        updated = app.update_submission(request_id, {"status": "待補資料", "owner_unit": "管理部"}, ADMIN)
        self.assertEqual(len(app.get_notifications(USER)), before)
        self.assertEqual(len(updated["messages"]), 1)
        self.assertEqual(updated["history"][0]["detail"], "需求內容已更新")

    def test_reply_is_only_possible_after_admin_has_written(self):
        item = app.create_submission(self.idea(), [], USER)
        self.assertFalse(app.get_submission(item["id"], USER)["can_reply"])
        with self.assertRaisesRegex(PermissionError, "管理部回覆後"):
            app.add_reply(item["id"], {"body": "想先問問題"}, [], USER)
        app.update_submission(item["id"], {"status": "評估中", "supplement_note": "收到"}, ADMIN)
        self.assertTrue(app.get_submission(item["id"], USER)["can_reply"])
        self.assertFalse(app.get_submission(item["id"], ADMIN)["can_reply"])

    def test_supplement_request_keeps_its_own_form_instead_of_the_reply_box(self):
        request_id = self.replied_request(status="待補資料")
        self.assertFalse(app.get_submission(request_id, USER)["can_reply"])
        with self.assertRaises(PermissionError):
            app.add_reply(request_id, {"body": "x"}, [], USER)

    def test_reply_needs_text_or_a_file_and_is_length_limited(self):
        request_id = self.replied_request()
        with self.assertRaisesRegex(ValueError, "回覆內容"):
            app.add_reply(request_id, {"body": "   "}, [], USER)
        with self.assertRaisesRegex(ValueError, "字以內"):
            app.add_reply(request_id, {"body": "字" * 2001}, [], USER)
        item = app.add_reply(request_id, {"body": ""}, [{"filename": "a.pdf", "content_type": "application/pdf", "content": b"%PDF"}], USER)
        self.assertEqual(item["messages"][-1]["attachments"][0]["original_name"], "a.pdf")

    def test_only_the_owner_requester_can_reply(self):
        request_id = self.replied_request()
        self.assertIsNone(app.add_reply(request_id, {"body": "我也想回"}, [], OTHER_USER))
        with self.assertRaises(PermissionError):
            app.add_reply(request_id, {"body": "管理員走這裡"}, [], ADMIN)
        self.assertEqual(len(app.get_submission(request_id, ADMIN)["messages"]), 1)

    def test_old_admin_notes_become_the_first_message_once(self):
        item = app.create_submission(self.idea(), [], USER)
        with app.connect() as db:
            db.execute("DROP TABLE request_messages")
            db.execute("UPDATE submissions SET supplement_note = '開發建議：先合併成一個子系統' WHERE id = ?", (item["id"],))
        app.init_db()
        self.assertEqual([(m["author_role"], m["body"]) for m in app.get_submission(item["id"], USER)["messages"]],
                         [("admin", "開發建議：先合併成一個子系統")])
        self.assertTrue(app.get_submission(item["id"], USER)["can_reply"])
        app.init_db()
        self.assertEqual(len(app.get_submission(item["id"], USER)["messages"]), 1)

    # ── 附件：可預覽的類型在瀏覽器內開啟，其餘維持下載 ──────────────────

    def serve_as(self, user):
        patcher = patch.object(app, "current_user", return_value=user)
        patcher.start()
        self.addCleanup(patcher.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return f"http://127.0.0.1:{server.server_address[1]}"

    def fetch(self, url):
        try:
            with urllib.request.urlopen(url) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def attach(self, filename, content, content_type="application/octet-stream"):
        item = app.create_submission(self.idea(), [{"filename": filename, "content_type": content_type, "content": content}], USER)
        return item["attachments"][0]

    def test_inline_types_are_decided_by_extension(self):
        self.assertEqual(app.inline_content_type("畫面.PDF"), "application/pdf")
        self.assertEqual(app.inline_content_type("shot.jpeg"), "image/jpeg")
        for name in ("page.html", "logo.svg", "報表.xlsx", "規格.docx", "noext"):
            self.assertIsNone(app.inline_content_type(name))

    def test_attachment_list_flags_previewable_files(self):
        item = app.create_submission(self.idea(), [
            {"filename": "a.pdf", "content_type": "application/pdf", "content": b"%PDF-1.4"},
            {"filename": "b.xlsx", "content_type": "application/octet-stream", "content": b"x"},
        ], USER)
        self.assertEqual([a["previewable"] for a in item["attachments"]], [True, False])

    def test_pdf_opens_inline_and_download_flag_forces_save(self):
        base = self.serve_as(ADMIN)
        att = self.attach("規格 說明.pdf", b"%PDF-1.4 demo", "application/pdf")
        status, headers, body = self.fetch(f"{base}/api/attachments/{att['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/pdf")
        self.assertTrue(headers["Content-Disposition"].startswith("inline;"))
        self.assertIn("UTF-8''", headers["Content-Disposition"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIsNone(headers["Content-Security-Policy"])  # sandbox 會讓 Chrome 的 PDF 檢視器失效
        self.assertEqual(body, b"%PDF-1.4 demo")
        _, headers, _ = self.fetch(f"{base}/api/attachments/{att['id']}?download=1")
        self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))

    def test_image_ignores_uploader_content_type_and_is_sandboxed(self):
        base = self.serve_as(ADMIN)
        att = self.attach("screen.png", b"\x89PNG", "text/html")
        _, headers, _ = self.fetch(f"{base}/api/attachments/{att['id']}")
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertTrue(headers["Content-Disposition"].startswith("inline;"))
        self.assertEqual(headers["Content-Security-Policy"], "sandbox")

    def test_scriptable_and_office_files_are_never_inline(self):
        base = self.serve_as(ADMIN)
        for name, content_type in (("evil.html", "text/html"), ("evil.svg", "image/svg+xml"), ("報表.xlsx", "application/vnd.ms-excel")):
            att = self.attach(name, b"<script>alert(1)</script>", content_type)
            _, headers, _ = self.fetch(f"{base}/api/attachments/{att['id']}")
            self.assertTrue(headers["Content-Disposition"].startswith("attachment;"), name)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_big5_csv_is_served_as_readable_utf8(self):
        base = self.serve_as(ADMIN)
        att = self.attach("訂單.csv", "訂單編號,客戶\nA123,示範".encode("cp950"), "text/csv")
        _, headers, body = self.fetch(f"{base}/api/attachments/{att['id']}")
        self.assertEqual(headers["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertEqual(body.decode("utf-8"), "訂單編號,客戶\nA123,示範")

    def test_undecodable_text_falls_back_to_download(self):
        base = self.serve_as(ADMIN)
        att = self.attach("dump.txt", b"\xff\xfe\x00\x81", "text/plain")
        _, headers, body = self.fetch(f"{base}/api/attachments/{att['id']}")
        self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(body, b"\xff\xfe\x00\x81")

    def test_other_users_cannot_open_attachment(self):
        att = self.attach("a.pdf", b"%PDF", "application/pdf")
        base = self.serve_as(OTHER_USER)
        status, _, _ = self.fetch(f"{base}/api/attachments/{att['id']}")
        self.assertEqual(status, 404)

    def post_reply(self, base, request_id, body, files=()):
        boundary = "----replytest"
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="payload"\r\n\r\n{json.dumps({"body": body}, ensure_ascii=False)}\r\n'.encode()]
        for name, content_type, content in files:
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="attachments"; filename="{name}"\r\nContent-Type: {content_type}\r\n\r\n'.encode() + content + b"\r\n")
        data = b"".join(parts) + f"--{boundary}--\r\n".encode()
        request = urllib.request.Request(f"{base}/api/requests/{request_id}/replies", data=data, method="POST",
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_reply_upload_over_http_and_admin_opens_the_image_in_the_browser(self):
        request_id = self.replied_request()
        status, item = self.post_reply(self.serve_as(USER), request_id, "截圖如附", [("錯誤畫面.png", "text/html", b"\x89PNG fake")])
        self.assertEqual(status, 201)
        attachment = item["messages"][-1]["attachments"][0]
        status, headers, body = self.fetch(f"{self.serve_as(ADMIN)}/api/attachments/{attachment['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png", "類型由副檔名決定，不信任上傳者提供的 text/html")
        self.assertTrue(headers["Content-Disposition"].startswith("inline"))
        self.assertEqual(body, b"\x89PNG fake")

    def test_reply_endpoint_rejects_strangers_and_early_replies(self):
        request_id = self.replied_request()
        self.assertEqual(self.post_reply(self.serve_as(OTHER_USER), request_id, "我是路人")[0], 404)
        early = app.create_submission(self.idea(), [], USER)
        status, payload = self.post_reply(self.serve_as(USER), early["id"], "太早了")
        self.assertEqual(status, 403)
        self.assertIn("管理部回覆後", payload["error"])
        self.assertEqual(self.post_reply(self.serve_as(USER), request_id, "")[0], 400)

    def test_conversation_pages_start_at_every_admin_message(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("沒有 node，略過前端分頁規則檢查")
        source = (Path(app.__file__).parent / "static" / "app.js").read_text()
        start = source.index("function rounds(")
        func = source[start:source.index("\n", start)]
        def pages(messages):
            script = func + f"; console.log(JSON.stringify(rounds({json.dumps(messages)}).map(r => [r.admin && r.admin.id, r.users.map(u => u.id)])))"
            return json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
        m = lambda id, role: {"id": id, "author_role": role}
        self.assertEqual(pages([]), [])
        self.assertEqual(pages([m(1, "admin"), m(2, "user"), m(3, "user"), m(4, "admin"), m(5, "admin"), m(6, "user")]),
                         [[1, [2, 3]], [4, []], [5, [6]]], "管理部每提一次就是一頁，之後的提報者回覆歸在同一頁")
        self.assertEqual(pages([m(1, "user"), m(2, "admin")]), [[None, [1]], [2, []]])

    # ── 管理者後台：使用者填寫的欄位都要看得到 ──────────────────────────

    def test_admin_detail_view_renders_every_collected_field(self):
        source = (Path(app.__file__).parent / "static" / "app.js").read_text()
        start = source.index("async function openDetail")
        detail_view = source[start:source.index("function adminEditor", start)]
        missing = [field for field in app.FIELDS if not re.search(rf"\bx\.{field}\b", detail_view)]
        self.assertEqual(missing, [], f"後台明細沒有顯示這些使用者填寫的欄位：{missing}")


    # ── 管理部 TODO（todo-system）讀取「已列入排程」的內部 API ───────────

    TODO_KEY = "todo-sync-test-key"

    def todo_call(self, method, path, body=None, key=TODO_KEY):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if key is not None:
            request.add_header("X-Internal-Api-Key", key)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

    def scheduled_request(self):
        item = app.create_submission(self.idea(), [{"filename": "流程圖.pdf", "content_type": "application/pdf", "content": b"%PDF-1.4"}], USER)
        app.update_submission(item["id"], {"status": "已列入排程", "supplement_note": "請再提供訂單範例", "owner_unit": "管理部"}, ADMIN)
        with patch.object(notification_client, "dispatch"):
            app.add_reply(item["id"], {"body": "範例如附"}, [{"filename": "orders.xlsx", "content_type": "application/octet-stream", "content": b"xlsx!"}], USER)
        return item["id"]

    def test_todo_key_must_be_real(self):
        import todo_export
        self.assertEqual(todo_export.usable_key("  " + self.TODO_KEY + "  "), self.TODO_KEY)
        for bad in ("", "   ", "short", "replace-with-a-long-random-value", "Replace-With-Something-Long-Enough"):
            self.assertEqual(todo_export.usable_key(bad), "", f"{bad!r} 不能當成金鑰")

    def test_todo_api_is_closed_without_a_key(self):
        with patch.object(app, "TODO_SYNC_KEY", ""):
            self.assertEqual(self.todo_call("POST", "/internal/todo/requests", {"include": []})[0], 404)
            self.assertEqual(self.todo_call("GET", "/internal/todo/attachments/1")[0], 404)

    def test_todo_api_rejects_a_missing_or_wrong_key(self):
        with patch.object(app, "TODO_SYNC_KEY", self.TODO_KEY):
            for key in (None, "", "wrong", self.TODO_KEY + "x"):
                self.assertEqual(self.todo_call("POST", "/internal/todo/requests", {"include": []}, key=key)[0], 401, key)
                self.assertEqual(self.todo_call("GET", "/internal/todo/attachments/1", key=key)[0], 401, key)

    def test_todo_api_exports_scheduled_requests_with_conversation_and_attachments(self):
        self.scheduled_request()
        waiting = app.create_submission({**self.idea(), "title": "還在評估"}, [], USER)
        app.update_submission(waiting["id"], {"status": "評估中"}, ADMIN)
        with patch.object(app, "TODO_SYNC_KEY", self.TODO_KEY):
            status, body, _headers = self.todo_call("POST", "/internal/todo/requests", {"include": []})
        self.assertEqual(status, 200)
        items = json.loads(body)["items"]
        self.assertEqual([i["title"] for i in items], ["出貨提醒"], "還在評估中的需求不輸出")
        item = items[0]
        self.assertEqual((item["requestNo"], item["status"], item["priority"], item["requester"], item["department"], item["ownerUnit"]),
                         (f"REQ-{datetime.now().year}-0001", "已列入排程", "高", "王小明", "業務部", "管理部"))
        self.assertTrue(item["scheduledAt"], "要能知道是什麼時候被列入排程的")
        labels = {f["label"]: f["value"] for f in item["fields"]}
        self.assertEqual((labels["遇到的問題"], labels["問題補充說明"]), ("容易忘記", "容易忘記追蹤"))
        self.assertIn("預期成果與交付內容", labels)
        self.assertNotIn("處理流程", labels, "空白的欄位不輸出")
        self.assertEqual([(m["role"], m["author"], m["body"]) for m in item["messages"]],
                         [("admin", "管理部", "請再提供訂單範例"), ("user", "王小明", "範例如附")])
        self.assertTrue(all(m["createdAt"] for m in item["messages"]), "每則回覆都有時間")
        self.assertEqual([a["name"] for a in item["attachments"]], ["流程圖.pdf"], "需求本身的附件")
        self.assertEqual([a["name"] for a in item["messages"][1]["attachments"]], ["orders.xlsx"], "回覆的附件掛在那則回覆上")
        self.assertNotIn("requester_username", json.dumps(item), "不輸出提出人的帳號")
        self.assertNotIn("stored_name", json.dumps(item), "不輸出儲存路徑")

    def test_todo_api_exports_requests_waiting_for_a_schedule_too(self):
        no = f"REQ-{datetime.now().year}"
        for number, status in ((1, "待排程"), (2, "已列入排程"), (3, "評估中"), (4, "待補資料"), (5, "暫緩 / 不執行")):
            item = app.create_submission({**self.idea(), "title": f"需求 {number}"}, [], USER)
            app.update_submission(item["id"], {"status": status}, ADMIN)
        with patch.object(app, "TODO_SYNC_KEY", self.TODO_KEY):
            items = json.loads(self.todo_call("POST", "/internal/todo/requests", {"include": []})[1])["items"]
        self.assertEqual([(i["requestNo"], i["status"]) for i in items], [(f"{no}-0001", "待排程"), (f"{no}-0002", "已列入排程")],
                         "待排程與已列入排程都要讓看板知道")
        self.assertIsNone(items[0]["scheduledAt"], "還只是待排程，沒有被列入排程的時間")
        self.assertTrue(items[1]["scheduledAt"])

    def test_todo_api_include_returns_requests_that_left_the_schedule(self):
        request_id = self.scheduled_request()
        app.update_submission(request_id, {"status": "暫緩 / 不執行"}, ADMIN)
        no = f"REQ-{datetime.now().year}-0001"
        with patch.object(app, "TODO_SYNC_KEY", self.TODO_KEY):
            plain = json.loads(self.todo_call("POST", "/internal/todo/requests", {"include": []})[1])["items"]
            included = json.loads(self.todo_call("POST", "/internal/todo/requests", {"include": [no, "REQ-0000-9999", 5]})[1])["items"]
        self.assertEqual(plain, [])
        self.assertEqual([(i["requestNo"], i["status"]) for i in included], [(no, "暫緩 / 不執行")])

    def test_todo_api_serves_attachments_as_downloads_only(self):
        self.scheduled_request()
        with patch.object(app, "TODO_SYNC_KEY", self.TODO_KEY):
            items = json.loads(self.todo_call("POST", "/internal/todo/requests", {"include": []})[1])["items"]
            attachment_id = items[0]["attachments"][0]["id"]
            status, body, headers = self.todo_call("GET", f"/internal/todo/attachments/{attachment_id}")
            missing = self.todo_call("GET", "/internal/todo/attachments/99999")[0]
        self.assertEqual((status, body), (200, b"%PDF-1.4"))
        self.assertTrue(headers["Content-Disposition"].startswith("attachment"))
        self.assertEqual(missing, 404)

    def test_todo_api_does_not_loosen_the_normal_login_requirement(self):
        with patch.object(app, "TODO_SYNC_KEY", self.TODO_KEY):
            self.assertEqual(self.todo_call("GET", "/api/requests", key=self.TODO_KEY)[0], 401, "金鑰只對 /internal/todo/* 有效")


if __name__=="__main__": unittest.main()
