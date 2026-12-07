"""付費 AI 工具申請分頁：規則、權限、補件對話、附件與通知。

和 test_app.py 一樣，直接呼叫 app.py／ai_tools.py 的真正函式，資料寫進每個測試自己的 SQLite 檔。
"""

import json
import re
import shutil
import subprocess
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import ai_tools
import app
import notification_client
import requester_names

USER = {"username": "E0001", "name": "王小明", "department": "業務部", "email": "e0001@example.invalid", "roles": ["request:user"]}
OTHER_USER = {"username": "E0002", "name": "李小華", "department": "研發部", "roles": ["request:user"]}
ADMIN = {"username": "A0001", "name": "陳主管", "department": "管理部", "roles": ["request:admin"]}
SUPPLEMENT = {"review_result": "supplement", "review_comment": "請補充使用情境。", "application_type": "short"}
APPROVE = {"review_result": "full_approve", "review_comment": "同意使用既有資源。", "approved_plan": "既有資源調配",
           "actual_usage_method": "web", "vm_result": "unneeded", "application_type": "short"}


class AIToolApplicationTests(unittest.TestCase):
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
        shutil.rmtree(app.UPLOAD_DIR, ignore_errors=True)

    def payload(self, **changes):
        data = {
            "email": "e0001@example.invalid", "extension": "123", "requested_plan": "ChatGPT Business",
            "plan_tier": "business_standard", "other_plan": "", "plan_url": "", "start_date": "2026-01-31",
            "end_date": "2026-07-31", "usage_frequency": "daily", "expected_users": "1", "purposes": ["document"],
            "other_purpose": "", "usage_description": "整理業務文件，提升撰寫效率。", "expected_benefit": "縮短文件整理時間。", "current_usage": "free", "paid_reasons": ["quota"], "paid_reason_other": "",
            "requires_installation": "web", "data_types": ["internal"], "upload_internal_files": "no",
            "security_agreement": True,
        }
        data.update(changes)
        return data

    def create(self, user=USER, **changes):
        return app.ai_write(ai_tools.create_application, self.payload(**changes), user)

    def get(self, application_id, user=ADMIN):
        return app.ai_read(ai_tools.get, application_id, user)

    def count(self, table):
        with app.connect() as db:
            return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # ── 規則 ──────────────────────────────────────────────────────

    def test_calendar_month_boundary_and_vm_rule(self):
        self.assertEqual(ai_tools.application_type_for(date(2026, 1, 31), date(2026, 7, 31)), "short")
        self.assertEqual(ai_tools.application_type_for(date(2026, 1, 31), date(2026, 8, 1)), "long")
        self.assertEqual(ai_tools.six_month_anniversary(date(2026, 8, 31)), date(2027, 2, 28))
        self.assertEqual(ai_tools.vm_assessment_for(["document"], "web"), "unneeded")
        self.assertEqual(ai_tools.vm_assessment_for(["coding"], "web"), "evaluate")
        self.assertEqual(ai_tools.vm_assessment_for(["document"], "unsure"), "evaluate")

    def test_submission_is_numbered_per_year_and_never_reuses_a_number(self):
        year = datetime.now().year
        first = self.create()
        self.assertEqual(first["application_no"], f"AI-{year}-0001")
        self.assertEqual((first["application_type"], first["vm_assessment"], first["status"]), ("short", "unneeded", "pending"))
        second = self.create()
        app.ai_write(ai_tools.delete_application, second["id"], USER, app.UPLOAD_DIR)
        self.assertEqual(self.create()["application_no"], f"AI-{year}-0003")

    def test_applicant_identity_comes_from_the_iam_session(self):
        item = self.create(applicant_name="冒名", department="研發部")
        self.assertEqual((item["applicant_username"], item["applicant_name"], item["department"]), ("E0001", "王小明", "業務部"))
        no_department = {**USER, "department": ""}
        self.assertEqual(self.create(no_department, department="資訊部")["department"], "資訊部")
        with self.assertRaisesRegex(ValueError, "所屬部門"):
            self.create(no_department)

    def test_validation_rejects_what_the_original_form_rejected(self):
        long_dates = {"end_date": "2026-08-01"}
        cases = [
            {"end_date": "2026-01-01"},
            {"expected_users": "0"},
            {"expected_users": "兩人"},
            {"security_agreement": False},
            {"security_agreement": "on"},
            {**long_dates, "requested_plan": "other", "plan_tier": "", "other_plan": ""},
            {**long_dates, "requested_plan": "other", "plan_tier": "", "other_plan": "Perplexity", "plan_url": "javascript:alert(1)"},
            {"purposes": ["other"]},
            {"purposes": []},
            {"purposes": ["mining"]},
            {"data_types": []},
            {"email": "not-an-email"},
            {"requested_plan": "Unknown"},
            {"requires_installation": ""},
        ]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.create(**changes)
        self.assertEqual(self.count("ai_applications"), 0)

    def test_plan_tier_and_long_term_purchase_rule(self):
        with self.assertRaisesRegex(ValueError, "請選擇對應的方案級距"):
            self.create(requested_plan="Claude Max", plan_tier="pro_200", end_date="2026-08-01")
        item = self.create(requested_plan="Claude Max", plan_tier="max_5x", end_date="2026-08-01")
        self.assertEqual(item["application_type"], "long")
        self.assertEqual(item["plan_label"], "Claude Max · Max 5x")
        ultra = self.create(requested_plan="Claude Ultra", plan_tier="", end_date="2026-08-01")
        self.assertEqual((ultra["application_type"], ultra["plan_tier"], ultra["plan_label"]), ("long", "", "Claude Ultra"))
        other = self.create(requested_plan="other", plan_tier="", other_plan="Perplexity Pro", plan_url="https://example.com/plans", end_date="2026-12-31")
        self.assertEqual(other["plan_label"], "Perplexity Pro")

    def test_max_20x_was_renamed_to_ultra(self):
        options = ai_tools.options()
        self.assertIn("Claude Ultra", [code for code, _ in options["plans"]])
        self.assertNotIn("Claude Ultra", options["short_term_plans"])
        self.assertNotIn("max_20x", [code for code, _ in options["plan_tiers"]["Claude Max"]])
        # 新申請不能再選已經不存在的 Max 20x
        with self.assertRaisesRegex(ValueError, "請選擇對應的方案級距"):
            self.create(requested_plan="Claude Max", plan_tier="max_20x", end_date="2026-08-01")

    def test_legacy_max_20x_applications_are_renamed_when_the_app_starts(self):
        legacy = self.create(requested_plan="Claude Max", plan_tier="max_5x", end_date="2026-08-01")
        keep = self.create(requested_plan="Claude Max", plan_tier="max_5x", end_date="2026-08-01")
        with app.connect() as db:  # 舊資料：改名前申請單裡存的是 Claude Max／max_20x
            db.execute("UPDATE ai_applications SET plan_tier = 'max_20x' WHERE id = ?", (legacy["id"],))
        before = self.get(legacy["id"])
        self.assertEqual(before["plan_label"], "Claude Max · max_20x")  # 沒有改名處理時會顯示出原始代碼
        for _ in range(2):  # 重新啟動兩次，結果相同
            app.init_db()
            item = self.get(legacy["id"])
            self.assertEqual((item["requested_plan"], item["plan_tier"], item["plan_label"]), ("Claude Ultra", "", "Claude Ultra"))
            self.assertEqual(item["updated_at"], before["updated_at"])
            self.assertEqual(self.get(keep["id"])["plan_label"], "Claude Max · Max 5x")
        # 改名後舊申請仍可被申請人修改重送
        changed = app.ai_write(ai_tools.update_application, legacy["id"], self.payload(requested_plan="Claude Ultra", plan_tier="", end_date="2026-08-01"), USER)
        self.assertEqual(changed["plan_label"], "Claude Ultra")

    def test_short_term_only_uses_existing_account_plans(self):
        for plan, tier in (("ChatGPT Pro", "pro_100"), ("Claude Max", "max_5x"), ("Claude Ultra", ""), ("other", "")):
            with self.subTest(plan=plan), self.assertRaisesRegex(ValueError, "短期使用僅提供 ChatGPT Business 標準席位、Claude Pro、Google AI Pro"):
                self.create(requested_plan=plan, plan_tier=tier, other_plan="自訂方案")
        with self.assertRaisesRegex(ValueError, "短期使用僅提供 ChatGPT Business 標準席位。"):
            self.create(plan_tier="business_premium")
        item = self.create(plan_tier="")
        self.assertEqual(item["plan_tier"], "business_standard")
        self.assertEqual(item["plan_label"], "ChatGPT Business · 標準席位")

    def test_unused_plan_and_purpose_details_are_not_kept(self):
        item = self.create(requested_plan="Claude Pro", plan_tier="pro_100", other_plan="殘留", plan_url="https://x.example", other_purpose="殘留")
        self.assertEqual((item["plan_tier"], item["other_plan"], item["plan_url"], item["other_purpose"]), ("", "", "", ""))

    # ── 申請人修改、草稿、取消、刪除 ─────────────────────────────────

    def test_edit_rechecks_short_term_plan_limits(self):
        item = self.create(requested_plan="Claude Max", plan_tier="max_5x", end_date="2026-08-01")
        with self.assertRaisesRegex(ValueError, "短期使用僅提供"):
            app.ai_write(ai_tools.update_application, item["id"], self.payload(requested_plan="Claude Max", plan_tier="max_5x"), USER)
        self.assertEqual(self.get(item["id"])["application_type"], "long")
        changed = app.ai_write(ai_tools.update_application, item["id"], self.payload(requested_plan="Claude Pro", plan_tier=""), USER)
        self.assertEqual((changed["application_type"], changed["requested_plan"], changed["status"]), ("short", "Claude Pro", "pending"))
        self.assertEqual(changed["history"][0]["comment"], "申請人修改資料並重新送審")

    def test_save_draft_then_submit_notifies_only_on_submit(self):
        with patch.object(notification_client, "dispatch") as dispatch:
            draft = self.create(action="draft")
            dispatch.assert_not_called()
            self.assertEqual(draft["status"], "draft")
            still_draft = app.ai_write(ai_tools.update_application, draft["id"], self.payload(action="draft", extension="456"), USER)
            dispatch.assert_not_called()
            self.assertEqual((still_draft["status"], still_draft["extension"]), ("draft", "456"))
            submitted = app.ai_write(ai_tools.update_application, draft["id"], self.payload(action="submit"), USER)
        self.assertEqual(submitted["status"], "pending")
        self.assertEqual([h["comment"] for h in submitted["history"]], ["送出草稿", "更新草稿", "儲存草稿"])
        self.assertEqual(dispatch.call_args.args[0], notification_client.notify_ai_application_submitted)
        self.assertEqual(dispatch.call_args.args[1]["id"], draft["id"])
        self.assertFalse(dispatch.call_args.args[4], "草稿第一次送出不算重新送審")

    def test_editing_a_submitted_application_sends_it_back_to_review(self):
        item = self.create()
        with app.connect() as db:  # 舊案件的「管理部審核中」
            db.execute("UPDATE ai_applications SET status = 'reviewing' WHERE id = ?", (item["id"],))
        with patch.object(notification_client, "dispatch") as dispatch:
            changed = app.ai_write(ai_tools.update_application, item["id"], self.payload(usage_description="修正後的業務需求。", action="draft"), USER)
        self.assertEqual((changed["status"], changed["usage_description"]), ("pending", "修正後的業務需求。"))
        self.assertTrue(dispatch.call_args.args[4], "已送出的案件修改後算重新送審")

    def test_only_the_applicant_can_change_an_open_application(self):
        item = self.create()
        self.assertIsNone(app.ai_write(ai_tools.update_application, item["id"], self.payload(), OTHER_USER))
        self.assertIsNone(app.ai_write(ai_tools.delete_application, item["id"], OTHER_USER, app.UPLOAD_DIR))
        for action in (lambda: app.ai_write(ai_tools.update_application, item["id"], self.payload(), ADMIN),
                       lambda: app.ai_write(ai_tools.delete_application, item["id"], ADMIN, app.UPLOAD_DIR),
                       lambda: app.ai_write(ai_tools.cancel_application, item["id"], ADMIN)):
            with self.assertRaises(PermissionError):
                action()
        self.assertFalse(self.get(item["id"], ADMIN)["can_edit"])
        self.assertTrue(self.get(item["id"], USER)["can_edit"])

    def test_approved_application_cannot_be_edited_or_deleted_but_can_be_cancelled(self):
        item = self.create()
        app.ai_write(ai_tools.review_application, item["id"], APPROVE, ADMIN)
        detail = self.get(item["id"], USER)
        self.assertEqual((detail["can_edit"], detail["can_delete"], detail["can_cancel"]), (False, False, True))
        with self.assertRaises(PermissionError):
            app.ai_write(ai_tools.update_application, item["id"], self.payload(), USER)
        with self.assertRaises(PermissionError):
            app.ai_write(ai_tools.delete_application, item["id"], USER, app.UPLOAD_DIR)
        cancelled = app.ai_write(ai_tools.cancel_application, item["id"], USER)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["history"][0]["comment"], "申請人取消申請")
        with self.assertRaises(PermissionError):
            app.ai_write(ai_tools.cancel_application, item["id"], USER)

    def test_delete_removes_rows_but_keeps_other_applications(self):
        item, other = self.create(), self.create()
        app.ai_write(ai_tools.review_application, item["id"], SUPPLEMENT, ADMIN)
        self.assertEqual(app.ai_write(ai_tools.delete_application, item["id"], USER, app.UPLOAD_DIR), {"ok": True})
        self.assertIsNone(self.get(item["id"]))
        self.assertIsNotNone(self.get(other["id"]))
        with app.connect() as db:
            for table in ("ai_application_history", "ai_application_reviews", "ai_application_messages", "ai_notifications"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table} WHERE application_id = ?", (item["id"],)).fetchone()[0], 0, table)

    # ── 管理部審核、補件對話、處理狀態 ──────────────────────────────

    def test_review_supplement_reply_approve_and_status(self):
        item = self.create()
        reviewed = app.ai_write(ai_tools.review_application, item["id"], SUPPLEMENT, ADMIN)
        self.assertEqual(reviewed["status"], "supplement")
        self.assertEqual([(m["author_role"], m["author_name"], m["body"]) for m in reviewed["messages"]], [("admin", "管理部", "請補充使用情境。")])
        mine = self.get(item["id"], USER)
        self.assertTrue(mine["can_reply"] and mine["can_edit"])
        replied = app.ai_write(ai_tools.add_message, item["id"], {"body": "新增具體使用情境：撰寫提案初稿。"}, [], USER, app.UPLOAD_DIR)
        self.assertEqual(replied["status"], "pending")
        self.assertEqual(len(replied["messages"]), 2)
        self.assertTrue(self.get(item["id"], USER)["can_reply"], "管理部開過對話後，待審核時申請人仍可補充")
        with self.assertRaisesRegex(ValueError, "核准時必填"):
            app.ai_write(ai_tools.review_application, item["id"], {**APPROVE, "vm_result": ""}, ADMIN)
        approved = app.ai_write(ai_tools.review_application, item["id"], APPROVE, ADMIN)
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(len(approved["reviews"]), 2)
        self.assertEqual(len(approved["history"]), 4)
        self.assertEqual([code for code, _ in approved["status_options"]], ["purchasing", "allocating", "closed"])
        self.assertFalse(self.get(item["id"], USER)["can_reply"])
        with self.assertRaises(PermissionError):
            app.ai_write(ai_tools.review_application, item["id"], APPROVE, ADMIN)
        active = app.ai_write(ai_tools.change_status, item["id"], {"status": "allocating", "comment": "使用權限已安排完成。"}, ADMIN)
        self.assertEqual((active["status"], active["status_label"], len(active["history"])), ("allocating", "帳號分配中", 5))
        with self.assertRaisesRegex(ValueError, "無效的狀態變更"):
            app.ai_write(ai_tools.change_status, item["id"], {"status": "pending"}, ADMIN)
        notices = app.get_notifications(USER)
        self.assertEqual([n["title"] for n in notices], ["付費 AI 工具申請進度：帳號分配中", "付費 AI 工具申請已核准", "付費 AI 工具申請待補件"])
        self.assertIn("使用權限已安排完成", notices[0]["message"])

    def test_review_type_adjustment_and_reject_reason(self):
        item = self.create()
        with self.assertRaisesRegex(ValueError, "選擇「不核准」時，請在審核意見寫明原因"):
            app.ai_write(ai_tools.review_application, item["id"], {"review_result": "reject", "application_type": "long"}, ADMIN)
        rejected = app.ai_write(ai_tools.review_application, item["id"], {"review_result": "reject", "review_comment": "預算不足", "application_type": "long"}, ADMIN)
        self.assertEqual((rejected["status"], rejected["application_type"]), ("rejected", "long"))
        self.assertEqual(rejected["reviews"][0]["approved_plan"], "", "不核准時不留核准欄位")
        detail = self.get(item["id"], USER)
        self.assertEqual((detail["can_edit"], detail["can_cancel"], detail["can_reply"]), (False, False, False))

    def test_only_admins_review_or_change_status(self):
        item = self.create()
        with self.assertRaises(PermissionError):
            app.ai_write(ai_tools.review_application, item["id"], APPROVE, USER)
        with self.assertRaises(PermissionError):
            app.ai_write(ai_tools.change_status, item["id"], {"status": "reviewing"}, USER)
        self.assertEqual(self.get(item["id"], USER)["status_options"], [])

    def test_conversation_rules(self):
        item = self.create()
        with self.assertRaisesRegex(PermissionError, "不能新增補件訊息"):
            app.ai_write(ai_tools.add_message, item["id"], {"body": "我先說"}, [], USER, app.UPLOAD_DIR)
        bad = [
            ({"body": "   "}, [], "請填寫回覆內容或上傳附件"),
            ({}, [{"filename": "script.exe", "content": b"bad"}], "請上傳 PDF、Office 文件、圖片或 TXT 檔案"),
            ({}, [{"filename": "big.pdf", "content": b"x" * (ai_tools.ATTACHMENT_MAX_BYTES + 1)}], "附件不可超過 10 MB"),
            ({}, [{"filename": "a.txt", "content": b"a"}, {"filename": "b.txt", "content": b"b"}], "只能附一個檔案"),
            ({"body": "字" * (ai_tools.MESSAGE_LIMIT + 1)}, [], "回覆內容請在"),
        ]
        for payload, files, message in bad:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                app.ai_write(ai_tools.add_message, item["id"], payload, files, ADMIN, app.UPLOAD_DIR)
        self.assertEqual(self.count("ai_application_messages"), 0)
        asked = app.ai_write(ai_tools.add_message, item["id"], {"body": "好"}, [], ADMIN, app.UPLOAD_DIR)
        self.assertEqual(asked["status"], "supplement", "管理部提出補件後案件轉為待補件")
        self.assertIsNone(app.ai_write(ai_tools.add_message, item["id"], {"body": "路人"}, [], OTHER_USER, app.UPLOAD_DIR))
        app.ai_write(ai_tools.add_message, item["id"], {"body": "已補充"}, [], USER, app.UPLOAD_DIR)
        app.ai_write(ai_tools.review_application, item["id"], APPROVE, ADMIN)
        with self.assertRaises(PermissionError):
            app.ai_write(ai_tools.add_message, item["id"], {"body": "還有一件事"}, [], ADMIN, app.UPLOAD_DIR)

    def test_stale_status_is_refused_instead_of_overwritten(self):
        item = self.create()
        with app.connect() as db:
            row = db.execute("SELECT * FROM ai_applications WHERE id = ?", (item["id"],)).fetchone()
            db.execute("UPDATE ai_applications SET status = 'reviewing' WHERE id = ?", (item["id"],))
            with self.assertRaisesRegex(ValueError, "剛被其他人更新"):
                ai_tools._set_status(db, row, "approved", ai_tools.now_iso())

    # ── 列表、篩選、匯出、本名 ─────────────────────────────────────

    def test_admin_filters_stats_and_csv_export(self):
        first = self.create(email="=1+1@example.invalid")
        second = self.create(OTHER_USER, requested_plan="Claude Pro", plan_tier="", email="e0002@example.invalid")
        listing = app.ai_read(ai_tools.list_applications, {"department": ["業務部"], "status": ["pending"]}, ADMIN)
        self.assertEqual([x["id"] for x in listing["items"]], [first["id"]])
        self.assertEqual((listing["stats"]["pending"], listing["stats"]["this_month"]), (2, 2))
        self.assertCountEqual(listing["departments"], ["業務部", "研發部"])
        today = date.today()
        by_date = lambda day: [x["id"] for x in app.ai_read(ai_tools.list_applications, {"date_from": [day.isoformat()], "date_to": [day.isoformat()]}, ADMIN)["items"]]
        self.assertCountEqual(by_date(today), [first["id"], second["id"]])
        self.assertEqual(by_date(today + timedelta(days=1)), [])
        keyword = app.ai_read(ai_tools.list_applications, {"q": [second["application_no"]]}, ADMIN)["items"]
        self.assertEqual([x["id"] for x in keyword], [second["id"]])
        mine = app.ai_read(ai_tools.list_applications, {}, USER)
        self.assertEqual(([x["id"] for x in mine["items"]], mine["stats"]["all"], mine["stats"]["pending"]), ([first["id"]], 1, 1))
        exported = app.ai_read(ai_tools.export_csv, {"department": ["業務部"]}, ADMIN)
        self.assertTrue(exported.startswith("﻿".encode()))
        text = exported.decode("utf-8-sig")
        self.assertIn(first["application_no"], text)
        self.assertNotIn(second["application_no"], text)
        self.assertIn("'=1+1@example.invalid", text, "避免試算表把輸入當公式")
        with self.assertRaises(PermissionError):
            app.ai_read(ai_tools.export_csv, {}, USER)

    def test_applicant_shows_the_legal_name_and_can_be_searched_by_it(self):
        item = self.create()
        self.legal_names = {"E0001": "王大明"}
        self.assertEqual(self.get(item["id"])["applicant_name"], "王大明")
        found = app.ai_read(ai_tools.list_applications, {"q": ["王大明"]}, ADMIN)["items"]
        self.assertEqual([x["id"] for x in found], [item["id"]])

    # ── 通知 ──────────────────────────────────────────────────────

    def test_central_notifications_follow_the_original_mail_points(self):
        with patch.object(notification_client, "dispatch") as dispatch:
            item = self.create()
            app.ai_write(ai_tools.review_application, item["id"], SUPPLEMENT, ADMIN)
            app.ai_write(ai_tools.add_message, item["id"], {"body": "已補充"}, [], USER, app.UPLOAD_DIR)
            app.ai_write(ai_tools.review_application, item["id"], APPROVE, ADMIN)
            app.ai_write(ai_tools.change_status, item["id"], {"status": "purchasing"}, ADMIN)
            app.ai_write(ai_tools.change_status, item["id"], {"status": "provisioning"}, ADMIN)
            app.ai_write(ai_tools.change_status, item["id"], {"status": "closed", "closing_note": "帳號已開通",
                                                               "activated_on": date.today().isoformat()}, ADMIN)
        self.assertEqual([c.args[0] for c in dispatch.call_args_list], [
            notification_client.notify_ai_application_submitted,
            notification_client.notify_ai_application_updated,
            notification_client.notify_ai_applicant_replied,
        ] + [notification_client.notify_ai_application_updated] * 4, "送出、補件、回覆、核准、請購、開通、結案都通知")

    def test_notifications_are_sent_only_after_the_change_is_saved(self):
        item = self.create()
        with patch.object(notification_client, "dispatch") as dispatch, \
                patch.object(ai_tools, "_history", side_effect=RuntimeError("寫入失敗")):
            with self.assertRaises(RuntimeError):
                app.ai_write(ai_tools.review_application, item["id"], APPROVE, ADMIN)
        dispatch.assert_not_called()
        self.assertEqual(self.get(item["id"])["status"], "pending", "交易失敗時狀態不變")

    def test_bell_merges_both_tabs_and_marks_ai_notices_read(self):
        request = app.create_submission({"title": "出貨提醒", "branch": "idea", "users": "業務", "problem_categories": "容易忘記",
                                         "frequency": "每天", "expected_output": "提醒", "actual_case": "A123"}, [], USER)
        app.update_submission(request["id"], {"status": "待補資料", "supplement_note": "請補 Excel"}, ADMIN)
        item = self.create()
        app.ai_write(ai_tools.review_application, item["id"], SUPPLEMENT, ADMIN)
        notices = app.get_notifications(USER)
        self.assertCountEqual([n["kind"] for n in notices], ["request", "ai"])
        ai_notice = next(n for n in notices if n["kind"] == "ai")
        self.assertEqual((ai_notice["application_id"], ai_notice["application_no"]), (item["id"], item["application_no"]))
        self.assertEqual(app.get_notifications(OTHER_USER), [])
        self.assertFalse(app.ai_read(ai_tools.mark_notification_read, ai_notice["id"], OTHER_USER))
        self.assertTrue(app.ai_read(ai_tools.mark_notification_read, ai_notice["id"], USER))
        self.assertEqual(next(n for n in app.get_notifications(USER) if n["kind"] == "ai")["is_read"], 1)

    # ── HTTP ─────────────────────────────────────────────────────

    def serve_as(self, user):
        patcher = patch.object(app, "current_user", return_value=user)
        patcher.start()
        self.addCleanup(patcher.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return f"http://127.0.0.1:{server.server_address[1]}"

    def call(self, base, method, path, body=None, files=()):
        headers, data = {}, None
        if files:
            boundary = "----aitest"
            parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="payload"\r\n\r\n{json.dumps(body or {}, ensure_ascii=False)}\r\n'.encode()]
            for name, content in files:
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="attachments"; filename="{name}"\r\nContent-Type: text/html\r\n\r\n'.encode() + content + b"\r\n")
            data = b"".join(parts) + f"--{boundary}--\r\n".encode()
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def test_http_routes_for_the_whole_flow(self):
        user = self.serve_as(USER)
        status, _, body = self.call(user, "GET", "/api/ai/options")
        self.assertEqual(status, 200)
        self.assertIn("coding", [p[0] for p in json.loads(body)["purposes"]])
        status, _, body = self.call(user, "POST", "/api/ai/applications", self.payload())
        self.assertEqual(status, 201)
        item = json.loads(body)
        status, _, body = self.call(user, "POST", "/api/ai/applications", self.payload(expected_users="0"))
        self.assertEqual((status, json.loads(body)["error"]), (400, "預計使用人數至少 1 人"))
        self.assertEqual(self.call(user, "PATCH", f"/api/ai/applications/{item['id']}", self.payload(extension="999"))[0], 200)
        self.assertEqual(self.call(user, "GET", "/api/ai/export.csv")[0], 403)
        self.assertEqual(self.call(user, "POST", f"/api/ai/applications/{item['id']}/review", APPROVE)[0], 403)
        self.assertEqual(self.call(user, "GET", "/api/ai/nothing")[0], 404)
        admin = self.serve_as(ADMIN)
        self.assertEqual(self.call(admin, "DELETE", f"/api/ai/applications/{item['id']}")[0], 403)
        status, _, body = self.call(admin, "POST", f"/api/ai/applications/{item['id']}/review", SUPPLEMENT)
        self.assertEqual((status, json.loads(body)["status"]), (200, "supplement"))
        status, headers, body = self.call(admin, "GET", "/api/ai/export.csv")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/csv; charset=utf-8"))
        self.assertIn(item["application_no"], body.decode("utf-8-sig"))
        stranger = self.serve_as(OTHER_USER)
        self.assertEqual(self.call(stranger, "GET", f"/api/ai/applications/{item['id']}")[0], 404)
        self.assertEqual(self.call(stranger, "DELETE", f"/api/ai/applications/{item['id']}")[0], 404)
        user = self.serve_as(USER)
        status, _, body = self.call(user, "GET", "/api/notifications")
        notice = next(n for n in json.loads(body)["items"] if n["kind"] == "ai")
        self.assertEqual(self.call(user, "PATCH", f"/api/ai/notifications/{notice['id']}/read", {})[0], 200)
        self.assertEqual(self.call(user, "DELETE", f"/api/ai/applications/{item['id']}")[0], 200)
        self.assertEqual(self.call(user, "GET", f"/api/ai/applications/{item['id']}")[0], 404)

    def test_conversation_attachment_is_scoped_and_removed_with_the_application(self):
        item = self.create()
        app.ai_write(ai_tools.review_application, item["id"], SUPPLEMENT, ADMIN)
        status, _, body = self.call(self.serve_as(USER), "POST", f"/api/ai/applications/{item['id']}/messages",
                                    {"body": "文件已附上。"}, [("補件說明.txt", b"supplement details")])
        self.assertEqual(status, 201)
        message = json.loads(body)["messages"][-1]
        self.assertEqual((message["attachment_name"], message["previewable"]), ("補件說明.txt", True))
        folder = app.UPLOAD_DIR / "ai" / item["application_no"]
        self.assertEqual(len(list(folder.iterdir())), 1)
        url = f"/api/ai/attachments/{message['id']}"
        status, headers, body = self.call(self.serve_as(ADMIN), "GET", url)
        self.assertEqual((status, body), (200, b"supplement details"))
        self.assertEqual(headers["Content-Type"], "text/plain; charset=utf-8", "類型由副檔名決定，不信任上傳者的 text/html")
        self.assertTrue(headers["Content-Disposition"].startswith("inline;"))
        _, headers, _ = self.call(self.serve_as(ADMIN), "GET", f"{url}?download=1")
        self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(self.call(self.serve_as(OTHER_USER), "GET", url)[0], 404)
        user = self.serve_as(USER)
        self.assertEqual(self.call(user, "GET", url)[0], 200)
        self.assertEqual(self.call(user, "DELETE", f"/api/ai/applications/{item['id']}")[0], 200)
        self.assertFalse(folder.exists())
        self.assertEqual(self.call(self.serve_as(ADMIN), "GET", url)[0], 404)

    # ── 前端與後端規則一致 ─────────────────────────────────────────

    def test_wizard_sends_every_field_the_server_reads(self):
        source = (Path(app.__file__).parent / "static" / "ai.js").read_text()
        fields = json.loads(re.search(r"const AI_FIELDS=(\[.*?\]);", source).group(1).replace("'", '"'))
        self.assertCountEqual(fields, [*self.payload(), "department"])

    def test_detail_view_shows_every_field_the_applicant_filled_in(self):
        source = (Path(app.__file__).parent / "static" / "ai.js").read_text()
        start = source.index("function aiInfo(")
        detail_view = source[start:source.index("function aiActions(", start)]
        shown = ["applicant_name", "department", "email", "extension", "plan_label", "start_date", "end_date",
                 "usage_frequency", "expected_users", "plan_url", "purposes", "other_purpose", "usage_description",
                 "expected_benefit", "requires_installation", "vm_assessment", "data_types", "upload_internal_files",
                 "security_agreement", "application_type", "current_usage", "paid_reasons", "paid_reason_other"]
        missing = [field for field in shown if not re.search(rf"\bx\.{field}\b", detail_view)]
        self.assertEqual(missing, [], f"申請明細沒有顯示這些欄位：{missing}")

    def test_wizard_and_server_agree_on_the_six_month_boundary(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("沒有 node，略過前端六個月判斷檢查")
        source = (Path(app.__file__).parent / "static" / "ai.js").read_text()
        start = source.index("function aiKindOf(")
        func = source[start:source.index("\n", start)]
        pairs = [(date(2026, 1, 31), date(2026, 7, 31)), (date(2026, 1, 31), date(2026, 8, 1)),
                 (date(2026, 8, 31), date(2027, 2, 28)), (date(2026, 8, 31), date(2027, 3, 1)),
                 (date(2027, 8, 29), date(2028, 2, 29)), (date(2027, 8, 30), date(2028, 3, 1)),
                 (date(2026, 10, 27), date(2027, 4, 27)), (date(2026, 10, 27), date(2027, 4, 28))]
        script = func + f"; console.log(JSON.stringify({json.dumps([[a.isoformat(), b.isoformat()] for a, b in pairs])}.map(([a, b]) => aiKindOf(a, b))))"
        browser = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(browser, [ai_tools.application_type_for(a, b) for a, b in pairs])


if __name__ == "__main__":
    unittest.main()
