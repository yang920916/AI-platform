"""付費 AI 工具使用期間 → 申請人的行事曆（中央 IAM）。

和 test_ai_tools.py 一樣，直接呼叫 app.py／ai_tools.py 的真正函式，資料寫進每個測試自己的 SQLite 檔；
送給中央 IAM 的內容在 notification_client._post_json 這一層攔下來（不連網路）。
"""

import importlib.util
import os
import shutil
import sys
import unittest
import uuid
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import ai_tools
import app
import calendar_sync
import notification_client
import requester_names

USER = {"username": "E0001", "name": "王小明", "department": "業務部", "email": "e0001@example.invalid", "roles": ["request:user"]}
OTHER_USER = {"username": "E0002", "name": "李小華", "department": "研發部", "email": "e0002@example.invalid", "roles": ["request:user"]}
ADMIN = {"username": "A0001", "name": "陳主管", "department": "管理部", "roles": ["request:admin"]}
APPROVE = {"review_result": "full_approve", "review_comment": "同意。", "approved_plan": "既有資源調配",
           "actual_usage_method": "web", "vm_result": "unneeded", "application_type": "short"}


class CalendarSyncTests(unittest.TestCase):
    def setUp(self):
        self.saved = (notification_client.ENABLED, notification_client.CLIENT_SECRET)
        notification_client.ENABLED = False  # 申請本身的通知不送（這裡只測行事曆同步）
        notification_client.CLIENT_SECRET = "test-secret-for-calendar-sync"
        app.DB_PATH = Path(__file__).parent / f"test-{uuid.uuid4().hex}.db"
        app.UPLOAD_DIR = Path(__file__).parent / f"uploads-{uuid.uuid4().hex}"
        app.init_db()
        calendar_sync.reset_for_tests()
        self.sent: list[dict] = []
        self.reply: dict | None = {"created": 0, "updated": 0, "removed": 0, "skipped": []}

        def fake_post(path, body, *, form=False):
            self.sent.append({"path": path, "body": body})
            return self.reply

        patcher = patch.object(notification_client, "_post_json", side_effect=fake_post)
        patcher.start()
        self.addCleanup(patcher.stop)
        names = patch.object(requester_names, "legal_names", side_effect=lambda: {})
        names.start()
        self.addCleanup(names.stop)
        # 管理部名單（評估日期只同步給管理部）；預設沒有管理部，只看申請人的使用期間
        self.admins: list[str] | None = []
        admins = patch.object(requester_names, "admin_usernames", side_effect=lambda: self.admins)
        admins.start()
        self.addCleanup(admins.stop)

    def tearDown(self):
        notification_client.ENABLED, notification_client.CLIENT_SECRET = self.saved
        calendar_sync.reset_for_tests()
        app.DB_PATH.unlink(missing_ok=True)
        shutil.rmtree(app.UPLOAD_DIR, ignore_errors=True)

    def payload(self, **changes):
        today = date.today()
        data = {
            "email": "e0001@example.invalid", "extension": "123", "requested_plan": "Claude Pro", "plan_tier": "",
            "other_plan": "", "plan_url": "", "start_date": (today + timedelta(days=2)).isoformat(),
            "end_date": (today + timedelta(days=100)).isoformat(), "usage_frequency": "daily", "expected_users": "1",
            "purposes": ["document"], "other_purpose": "", "usage_description": "整理業務文件，提升撰寫效率。",
            "expected_benefit": "縮短文件整理時間。", "current_usage": "free", "paid_reasons": ["quota"], "paid_reason_other": "", "requires_installation": "web", "data_types": ["internal"],
            "upload_internal_files": "no", "security_agreement": True,
        }
        data.update(changes)
        return data

    def approved(self, user=USER, **changes):
        item = app.ai_write(ai_tools.create_application, self.payload(**changes), user)
        app.ai_write(ai_tools.review_application, item["id"], APPROVE, ADMIN)
        return item

    def entries(self):
        return {entry["ref"]: entry for entry in self.sent[-1]["body"]["entries"]}

    # ── 清單怎麼來 ──

    def test_an_approved_application_becomes_start_and_end_entries_for_the_applicant(self):
        item = self.approved()
        today = date.today()
        start, end = (today + timedelta(days=2)).isoformat(), (today + timedelta(days=100)).isoformat()
        result = calendar_sync.run_once()
        self.assertTrue(result["ok"])
        self.assertEqual(self.sent[-1]["path"], "/api/client-calendar-sync")
        self.assertEqual(self.sent[-1]["body"]["client_secret"], "test-secret-for-calendar-sync")
        entries = self.entries()
        self.assertEqual(set(entries), {f"ai-{item['id']}-{start}:e0001", f"ai-{item['id']}-{end}:e0001"})
        first = entries[f"ai-{item['id']}-{start}:e0001"]
        self.assertEqual((first["username"], first["title"], first["date"], first["done"], first["path"]),
                         ("e0001", "【AI 工具】Claude Pro 使用期間開始", start, False, f"/?ai={item['id']}"))
        self.assertEqual(entries[f"ai-{item['id']}-{end}:e0001"]["title"], "【AI 工具】Claude Pro 使用期間結束")

    def test_only_cases_in_progress_or_with_a_delivered_account_are_listed(self):
        app.ai_write(ai_tools.create_application, self.payload(), USER)                               # 審核中
        rejected = app.ai_write(ai_tools.create_application, self.payload(), OTHER_USER)
        app.ai_write(ai_tools.review_application, rejected["id"], {**APPROVE, "review_result": "reject", "review_comment": "不符資格"}, ADMIN)
        kept = self.approved(user=OTHER_USER)
        for status in ("purchasing", "provisioning"):
            app.ai_write(ai_tools.change_status, kept["id"], {"status": status}, ADMIN)
            self.assertEqual({e["username"] for e in calendar_sync.desired_entries()}, {"e0002"})
            self.assertEqual(len(calendar_sync.desired_entries()), 2)
        app.ai_write(ai_tools.change_status, kept["id"], {"status": "closed", "closing_note": "帳號已開通",
                                                          "activated_on": date.today().isoformat()}, ADMIN)
        self.assertEqual(len(calendar_sync.desired_entries()), 2, "帳號已交付的結案案件照常同步")
        dropped = self.approved(user=OTHER_USER)
        app.ai_write(ai_tools.change_status, dropped["id"], {"status": "closed", "closing_note": "改用現有工具，不開帳號"}, ADMIN)
        self.assertEqual(len(calendar_sync.desired_entries()), 2, "沒有交付帳號就結案的不同步")
        legacy = self.approved()
        with app.connect() as db:
            db.execute("UPDATE ai_applications SET status = 'active', activated_on = ? WHERE id = ?", (date.today().isoformat(), legacy["id"]))
        app.ai_write(ai_tools.change_status, legacy["id"], {"status": "expired"}, ADMIN)
        self.assertEqual(len(calendar_sync.desired_entries()), 2, "舊案件到期後不再同步")

    def test_same_day_start_and_end_are_one_entry(self):
        day = (date.today() + timedelta(days=5)).isoformat()
        self.approved(start_date=day, end_date=day)
        entries = calendar_sync.desired_entries()
        self.assertEqual([(e["title"], e["date"]) for e in entries], [("【AI 工具】Claude Pro 使用期間開始、結束", day)])

    def test_other_plans_use_their_own_name(self):
        start = date.today() + timedelta(days=5)
        # 長期（超過六個月）才能申請「其他」方案
        item = app.ai_write(ai_tools.create_application, self.payload(
            requested_plan="other", other_plan="Perplexity Pro", start_date=start.isoformat(),
            end_date=(start + timedelta(days=400)).isoformat(),
        ), USER)
        app.ai_write(ai_tools.review_application, item["id"], {**APPROVE, "application_type": "long"}, ADMIN)
        titles = {e["title"] for e in calendar_sync.desired_entries()}
        self.assertEqual(titles, {"【AI 工具】Perplexity Pro 使用期間開始", "【AI 工具】Perplexity Pro 使用期間結束"})

    def test_dates_that_have_passed_are_done_so_they_never_look_overdue(self):
        self.approved(start_date="2026-01-01", end_date=(date.today() + timedelta(days=30)).isoformat())
        by_title = {e["title"]: e for e in calendar_sync.desired_entries()}
        self.assertTrue(by_title["【AI 工具】Claude Pro 使用期間開始"]["done"])
        self.assertFalse(by_title["【AI 工具】Claude Pro 使用期間結束"]["done"])

    # ── 對帳 ──

    def test_nothing_is_sent_again_until_something_changes(self):
        item = self.approved()
        self.assertTrue(calendar_sync.run_once()["ok"])
        self.assertTrue(calendar_sync.run_once().get("skipped"))
        self.assertEqual(len(self.sent), 1, "沒有變動就不重送")
        app.ai_write(ai_tools.change_status, item["id"], {"status": "closed", "closing_note": "不開帳號"}, ADMIN)
        self.assertTrue(calendar_sync.run_once()["ok"])
        self.assertEqual(self.sent[-1]["body"]["entries"], [], "沒有交付帳號就結案，清單變空，中央 IAM 會整批移除")
        self.assertTrue(calendar_sync.run_once(force=True)["ok"])
        self.assertEqual(len(self.sent), 3, "強制對帳不看有沒有變動")

    def test_a_rejected_post_is_reported_and_retried_next_round(self):
        self.approved()
        self.reply = None  # 中央 IAM 連不上或拒絕
        result = calendar_sync.run_once()
        self.assertFalse(result["ok"])
        self.assertIn("中央 IAM", calendar_sync.status()["lastError"])
        self.reply = {"created": 2, "updated": 0, "removed": 0, "skipped": []}
        self.assertTrue(calendar_sync.run_once()["ok"], "上一輪失敗沒有記成已送出，這一輪會再送")
        self.assertIsNone(calendar_sync.status()["lastError"])

    def test_it_stays_off_without_a_client_secret_or_when_switched_off(self):
        self.approved()
        notification_client.CLIENT_SECRET = ""
        self.assertTrue(calendar_sync.run_once()["skipped"])
        notification_client.CLIENT_SECRET = "test-secret-for-calendar-sync"
        with patch.object(calendar_sync, "ENABLED", False):
            self.assertTrue(calendar_sync.run_once()["skipped"])
        self.assertEqual(self.sent, [])

    # ── 跟中央 IAM 真正的驗證程式對照 ──

    def test_what_we_send_is_accepted_by_the_real_iam_parser(self):
        iam_root = Path(__file__).resolve().parents[2] / "central-iam"
        if not (iam_root / "iam" / "calendar_external.py").exists():
            self.skipTest("找不到中央 IAM 的程式碼")
        sys.path.insert(0, str(iam_root))
        try:
            os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
            spec = importlib.util.spec_from_file_location("iam_calendar_external_under_test", iam_root / "iam" / "calendar_external.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"載入不了中央 IAM 的驗證程式（缺少相依套件）：{exc}")
        finally:
            sys.path.remove(str(iam_root))
        self.approved()
        calendar_sync.run_once()
        parsed = module.parse_entries(self.sent[-1]["body"]["entries"])
        self.assertEqual(len(parsed), 2)


if __name__ == "__main__":
    unittest.main()
