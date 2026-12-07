"""V1「AI審核評估」：申請欄位、六種審核結果與核定席位、授權人員、試行與定期評估、排程、提醒、管理清單。

和 test_ai_tools.py 一樣直接呼叫 app.py／ai_tools.py／ai_evaluations.py 的真正函式，資料寫進每個測試自己的 SQLite 檔；
中央 IAM（人員名單、通知）在模組邊界替換成固定的回應，不連網路。
"""

import csv
import io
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
import calendar_sync
import evaluation_reminders
import notification_client
import requester_names

USER = {"username": "E0001", "name": "王小明", "department": "業務部", "email": "e0001@example.invalid", "roles": ["request:user"]}
OTHER_USER = {"username": "E0002", "name": "李小華", "department": "研發部", "roles": ["request:user"]}
ADMIN = {"username": "A0001", "name": "陳主管", "department": "管理部", "roles": ["request:admin"]}
PEOPLE = [
    {"username": "E0001", "name": "王小明", "department": "業務部", "active": True, "roles": ["request:user"]},
    {"username": "E0002", "name": "李小華", "department": "研發部", "active": True, "roles": ["request:user"]},
    {"username": "E0004", "name": "張大同", "department": "業務部", "active": True, "roles": ["request:user"]},
    {"username": "E0009", "name": "已離職", "department": "業務部", "active": False, "roles": ["request:user"]},
    {"username": "A0001", "name": "陳主管", "department": "管理部", "active": True, "roles": ["request:admin"]},
]
APPROVE_FIELDS = {"review_comment": "同意。", "approved_plan": "Claude Pro", "actual_usage_method": "web", "vm_result": "unneeded"}
TODAY = date.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class AIEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.saved = (notification_client.ENABLED, notification_client.CLIENT_SECRET)
        notification_client.ENABLED = False
        app.DB_PATH = Path(__file__).parent / f"test-{uuid.uuid4().hex}.db"
        app.UPLOAD_DIR = Path(__file__).parent / f"uploads-{uuid.uuid4().hex}"
        app.init_db()
        self.people = PEOPLE
        for target, kwargs in (
            ("legal_names", {"side_effect": lambda: {}}),
            ("directory", {"side_effect": lambda: self.people}),
        ):
            patcher = patch.object(requester_names, target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        notification_client.ENABLED, notification_client.CLIENT_SECRET = self.saved
        app.DB_PATH.unlink(missing_ok=True)
        shutil.rmtree(app.UPLOAD_DIR, ignore_errors=True)

    # ── 輔助 ──

    def payload(self, **changes):
        data = {
            "email": "e0001@example.invalid", "extension": "", "requested_plan": "Claude Pro", "plan_tier": "",
            "other_plan": "", "plan_url": "", "start_date": day(0), "end_date": day(60), "usage_frequency": "daily",
            "expected_users": "3", "purposes": ["document"], "other_purpose": "", "usage_description": "整理業務文件。",
            "current_usage": "free", "paid_reasons": ["quota", "features"], "paid_reason_other": "",
            "expected_benefit": "縮短文件整理時間。", "requires_installation": "web", "data_types": ["internal"],
            "upload_internal_files": "no", "security_agreement": True,
        }
        data.update(changes)
        return data

    def create(self, user=USER, **changes):
        return app.ai_write(ai_tools.create_application, self.payload(**changes), user)

    def create_long(self, **changes):
        return self.create(end_date=day(400), **changes)

    def review(self, item, result, **extra):
        body = {**APPROVE_FIELDS, "review_result": result, "application_type": item["application_type"], **extra}
        return app.ai_write(ai_tools.review_application, item["id"], body, ADMIN)

    def act(self, action, *args, user=ADMIN):
        return app.ai_write(action, *args, user)

    def get(self, application_id, user=ADMIN):
        return app.ai_read(ai_tools.get, application_id, user)

    def open_evaluations(self, item):
        return [e for e in item["evaluations"] if e["status"] == "open"]

    def evaluate(self, item, evaluation_id, **changes):
        body = {"actual_usage": "normal", "quota_shortage": "no", "unmet_needs": "no", "result": "keep",
                "suggested_seats": item["approved_seats"], "note": "", "internal_note": ""}
        body.update(changes)
        return app.ai_write(ai_evaluations.complete_evaluation, item["id"], evaluation_id, body, ADMIN)

    def status(self, item, status, **extra):
        return app.ai_write(ai_tools.change_status, item["id"], {"status": status, **extra}, ADMIN)

    def active_long(self, seats=2, activated=-5):
        """長期、部分核准，配發既有帳號後結案（帳號已交付，照 V1 規則評估）。"""
        item = self.create_long()
        approved = self.review(item, "partial_approve", approved_seats=seats, seat_note="先給兩席")
        self.status(approved, "allocating")
        return self.status(approved, "closed", activated_on=day(activated), closing_note="已配發公司帳號")

    # ── V1-S1 申請欄位 ──

    def test_new_application_fields_are_required(self):
        cases = [
            ({"current_usage": ""}, "請填寫目前使用情形"),
            ({"current_usage": "team"}, "目前使用情形不正確"),
            ({"paid_reasons": []}, "請至少選擇一項付費方案申請原因"),
            ({"paid_reasons": ["cheap"]}, "付費方案申請原因不正確"),
            ({"paid_reasons": ["other"]}, "選了「其他」，請填寫補充說明"),
            ({"expected_benefit": "  "}, "請填寫預期效益"),
        ]
        for changes, message in cases:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                self.create(**changes)
        item = self.create(paid_reasons=["other", "quota"], paid_reason_other="需要 API 串接")
        self.assertEqual((item["current_usage"], item["paid_reasons"], item["paid_reason_other"]),
                         ("free", ["other", "quota"], "需要 API 串接"))
        self.assertEqual(self.create(paid_reason_other="沒選其他就不留")["paid_reason_other"], "")

    def test_short_and_long_applications_share_the_new_fields(self):
        short, long = self.create(), self.create_long(current_usage="mixed")
        self.assertEqual((short["application_type"], long["application_type"]), ("short", "long"))
        self.assertEqual((short["current_usage"], long["current_usage"]), ("free", "mixed"))
        self.assertEqual(long["usage_frequency"], "daily", "既有欄位保留")

    def test_old_applications_stay_readable_and_are_completed_only_when_edited(self):
        item = self.create()
        with app.connect() as db:
            db.execute("UPDATE ai_applications SET current_usage = '', paid_reasons = '[]', expected_benefit = '' WHERE id = ?", (item["id"],))
        old = self.get(item["id"], USER)
        self.assertEqual((old["current_usage"], old["paid_reasons"], old["expected_benefit"]), ("", [], ""))
        with self.assertRaisesRegex(ValueError, "請填寫目前使用情形"):
            app.ai_write(ai_tools.update_application, item["id"], self.payload(current_usage=""), USER)
        updated = app.ai_write(ai_tools.update_application, item["id"], self.payload(), USER)
        self.assertEqual(updated["paid_reasons"], ["quota", "features"])

    # ── V1-S2 審核結果與核定席位 ──

    def test_full_approval_seats_equal_requested_users(self):
        item = self.create()
        with self.assertRaisesRegex(ValueError, "全數核准的核定席位數必須等於申請人數"):
            self.review(item, "full_approve", approved_seats="2")
        approved = self.review(item, "full_approve")
        self.assertEqual((approved["status"], approved["decision"], approved["approved_seats"]), ("approved", "full_approve", 3))
        self.assertEqual(approved["expected_users"], 3, "申請人數不會被核定數覆蓋")

    def test_partial_and_trial_seats_are_limited_and_explained(self):
        item = self.create()
        for seats, message in (("4", "不可高於申請人數"), ("0", "至少 1 席"), ("x", "請填寫核定席位數"), ("2", "請在核定說明寫明原因")):
            with self.subTest(seats=seats), self.assertRaisesRegex(ValueError, message):
                self.review(item, "partial_approve", approved_seats=seats)
        approved = self.review(item, "partial_approve", approved_seats="2", seat_note="先給兩席試用")
        self.assertEqual(approved["approved_seats"], 2)
        review = approved["reviews"][0]
        self.assertEqual((review["requested_users"], review["approved_seats"], review["seat_note"]), (3, 2, "先給兩席試用"))

    def test_trial_approval_needs_dates_and_schedules_its_evaluation(self):
        item = self.create()
        with self.assertRaisesRegex(ValueError, "請填寫試行開始日期"):
            self.review(item, "trial_approve", approved_seats="3")
        with self.assertRaisesRegex(ValueError, "試行結束日期不可早於開始日期"):
            self.review(item, "trial_approve", approved_seats="3", trial_start=day(10), trial_end=day(5), next_evaluation_date=day(10))
        approved = self.review(item, "trial_approve", approved_seats="3", trial_start=day(0), trial_end=day(30), next_evaluation_date=day(30))
        self.assertEqual((approved["trial_start"], approved["trial_end"]), (day(0), day(30)))
        self.assertEqual((approved["next_evaluation"]["kind"], approved["next_evaluation"]["due_date"]), ("trial", day(30)))
        self.assertTrue(any("系統排定試行期滿評估" in change for change in approved["auto_changes"]))
        auto = [entry for entry in approved["timeline"] if entry["auto"]]
        self.assertTrue(auto and auto[0]["actor"] == "系統", "系統自動排程要在時間軸看得到")

    def test_hold_supplement_and_reject_have_no_seats_and_hold_can_be_reviewed_again(self):
        item = self.create()
        with self.assertRaisesRegex(ValueError, "選擇「暫緩」時，請在審核意見寫明原因"):
            self.review(item, "hold", review_comment="")
        held = self.review(item, "hold", review_comment="等下季預算")
        self.assertEqual((held["status"], held["status_label"], held["decision"], held["approved_seats"]), ("on_hold", "暫緩", "hold", None))
        mine = self.get(item["id"], USER)
        self.assertEqual((mine["can_edit"], mine["can_cancel"], mine["can_reply"]), (False, False, False), "暫緩時申請人只能查看")
        self.assertTrue(held["can_review"])
        approved = self.review(held, "partial_approve", approved_seats="1", seat_note="先給一席")
        self.assertEqual((approved["status"], approved["decision"], len(approved["reviews"])), ("approved", "partial_approve", 2))
        self.assertEqual([r["review_result"] for r in approved["reviews"]], ["partial_approve", "hold"], "歷次決策都保留")
        rejected = self.review(self.create(), "reject", review_comment="不符資格")
        self.assertIsNone(rejected["approved_seats"])

    def test_applicants_cannot_review_assign_or_evaluate(self):
        item = self.active_long()
        for action, args in (
            (ai_tools.review_application, (item["id"], {"review_result": "full_approve"})),
            (ai_evaluations.assign_seat, (item["id"], {"username": "E0001"})),
            (ai_evaluations.update_service_dates, (item["id"], {"activated_on": day(-1)})),
            (ai_evaluations.set_approved_seats, (item["id"], {"approved_seats": 1})),
            (ai_evaluations.create_anomaly, (item["id"], {"reason": "unused"})),
            (ai_evaluations.complete_evaluation, (item["id"], 1, {})),
        ):
            with self.subTest(action=action.__name__), self.assertRaises(PermissionError):
                self.act(action, *args, user=USER)

    # ── V1-S2-07 授權人員 ──

    def test_one_person_per_seat_and_never_more_than_the_approved_seats(self):
        item = self.active_long(seats=2)
        first = self.act(ai_evaluations.assign_seat, item["id"], {"username": "E0001"})
        self.assertEqual((first["assigned_count"], first["assignments"][0]["name"]), (1, "王小明"))
        for username, message in (("e0001", "已經指派在這筆申請"), ("E0009", "帳號已停用"), ("nobody", "找不到這位同仁"), ("", "請選擇")):
            with self.subTest(username=username), self.assertRaisesRegex(ValueError, message):
                self.act(ai_evaluations.assign_seat, item["id"], {"username": username})
        self.act(ai_evaluations.assign_seat, item["id"], {"username": "E0002"})
        with self.assertRaisesRegex(ValueError, "已達核定席位數 2 席"):
            self.act(ai_evaluations.assign_seat, item["id"], {"username": "E0004"})
        released = self.act(ai_evaluations.release_seat, item["id"], first["assignments"][0]["id"], {"note": "調職"})
        self.assertEqual(released["assigned_count"], 1)
        again = self.act(ai_evaluations.assign_seat, item["id"], {"username": "E0004"})
        self.assertEqual(again["assigned_count"], 2)
        self.assertEqual(len(again["assignments"]), 3, "解除的人員留下紀錄")
        mine = self.get(item["id"], USER)
        self.assertEqual(mine["assigned_count"], 2)
        self.assertNotIn("assignments", mine, "申請人看不到授權人員名單")
        self.assertFalse(any("指派" in entry["title"] for entry in mine["timeline"]))

    def test_assignment_waits_for_iam_when_the_people_list_is_unavailable(self):
        item = self.active_long()
        self.people = None
        with self.assertRaisesRegex(ValueError, "暫時無法向中央 IAM 確認人員名單"):
            self.act(ai_evaluations.assign_seat, item["id"], {"username": "E0001"})

    def test_legacy_approval_keeps_its_decision_and_seats_are_backfilled_by_hand(self):
        item = self.create()
        with app.connect() as db:
            db.execute("UPDATE ai_applications SET status = 'active', decision = '' WHERE id = ?", (item["id"],))
            db.execute(
                "INSERT INTO ai_application_reviews (application_id, reviewer_username, reviewer_name, review_result, review_comment, "
                "approved_plan, actual_usage_method, vm_result, reviewed_at) VALUES (?, 'A0001', '陳主管', 'approve', '', 'x', 'web', 'unneeded', ?)",
                (item["id"], ai_tools.now_iso()),
            )
        app.init_db()  # 上線時重新啟動：舊案件照實際紀錄帶入目前審核結果
        old = self.get(item["id"])
        self.assertEqual((old["decision"], old["decision_label"], old["approved_seats"]), ("approve", "核准", None))
        self.assertIn("needs_data", old["attention"])
        self.assertIn("核定席位數", old["needs"])
        with self.assertRaisesRegex(ValueError, "請先補填核定席位數"):
            self.act(ai_evaluations.assign_seat, item["id"], {"username": "E0001"})
        with self.assertRaisesRegex(ValueError, "依據"):
            self.act(ai_evaluations.set_approved_seats, item["id"], {"approved_seats": 2})
        with self.assertRaisesRegex(ValueError, "1～3"):
            self.act(ai_evaluations.set_approved_seats, item["id"], {"approved_seats": 5, "note": "實際採購"})
        filled = self.act(ai_evaluations.set_approved_seats, item["id"], {"approved_seats": 2, "note": "實際採購 2 席"})
        self.assertEqual(filled["approved_seats"], 2)
        with self.assertRaisesRegex(ValueError, "已有核定席位數"):
            self.act(ai_evaluations.set_approved_seats, item["id"], {"approved_seats": 3, "note": "再改"})

    # ── 實際啟用日與長期週期（V1-S4-01、02）──

    def test_closing_after_delivery_needs_a_note_and_an_activation_date(self):
        item = self.review(self.create_long(), "full_approve")
        self.assertEqual(self.open_evaluations(item), [], "長期案件沒有實際啟用日就不排評估")
        self.status(item, "purchasing")
        with self.assertRaisesRegex(ValueError, "無效的狀態變更"):
            self.status(item, "allocating")
        self.status(item, "provisioning")
        with self.assertRaisesRegex(ValueError, "請填寫結案內容"):
            self.status(item, "closed", activated_on=day(-3))
        with self.assertRaisesRegex(ValueError, "請填寫實際啟用日"):
            self.status(item, "closed", closing_note="帳號已開通")
        with self.assertRaisesRegex(ValueError, "不可晚於今天"):
            self.status(item, "closed", closing_note="帳號已開通", activated_on=day(1))
        closed = self.status(item, "closed", closing_note="帳號已開通，邀請信寄到公司信箱", activated_on=day(-3))
        self.assertEqual((closed["status_label"], closed["closing_note"], closed["activated_on"]),
                         ("已結案", "帳號已開通，邀請信寄到公司信箱", day(-3)))
        self.assertEqual((closed["next_evaluation"]["kind"], closed["next_evaluation"]["due_date"]), ("first", day(27)),
                         "結案只代表申請流程完成，帳號照用、照常評估")
        self.assertTrue(closed["can_manage"] and closed["can_assign"])
        self.assertEqual(self.get(item["id"], USER)["closing_note"], "帳號已開通，邀請信寄到公司信箱", "申請人看得到結案內容")
        self.assertTrue(any(entry["title"] == "結案" for entry in self.get(item["id"], USER)["timeline"]))

    def test_new_status_names_and_the_purchase_and_allocation_paths(self):
        item = self.create()
        self.assertEqual(item["status_label"], "需求已送至管理部審核中")
        approved = self.review(item, "full_approve")
        self.assertEqual((approved["status_label"], [code for code, _ in approved["status_options"]]),
                         ("管理部已核准", ["purchasing", "allocating", "closed"]))
        purchasing = self.status(approved, "purchasing", comment="請購單 PR-1234")
        self.assertEqual((purchasing["status_label"], [code for code, _ in purchasing["status_options"]]),
                         ("送審至請購需求單", ["provisioning", "closed"]))
        self.assertTrue(self.get(item["id"], USER)["can_cancel"], "結案前都可以取消")
        provisioning = self.status(approved, "provisioning")
        self.assertEqual((provisioning["status_label"], [code for code, _ in provisioning["status_options"]]),
                         ("帳號開通中", ["closed"]))
        allocating = self.status(self.review(self.create(), "full_approve"), "allocating")
        self.assertEqual([code for code, _ in allocating["status_options"]], ["closed"], "帳號分配中直接結案")
        titles = [n["title"] for n in app.get_notifications(USER)]
        for expected in ("付費 AI 工具申請進度：送審至請購需求單", "付費 AI 工具申請進度：帳號開通中", "付費 AI 工具申請進度：帳號分配中"):
            self.assertIn(expected, titles)
        stats = app.ai_read(ai_tools.list_applications, {}, ADMIN)["stats"]
        self.assertEqual(stats["in_progress"], 2)

    def test_closing_without_an_account_stops_tracking(self):
        item = self.review(self.create(), "full_approve")
        self.assertEqual(self.open_evaluations(item)[0]["kind"], "short_end")
        closed = self.status(item, "closed", closing_note="改用部門既有工具，不另開帳號")
        self.assertEqual(self.open_evaluations(closed), [])
        self.assertTrue(any("結案時沒有交付帳號" in change for change in closed["auto_changes"]))
        self.assertFalse(closed["can_manage"])

    def test_first_evaluation_then_every_90_days_and_history_is_kept(self):
        item = self.active_long()
        first = self.open_evaluations(item)[0]
        done = self.evaluate(item, first["id"])
        self.assertEqual((done["next_evaluation"]["kind"], done["next_evaluation"]["due_date"]), ("periodic", day(90)))
        periodic = self.open_evaluations(done)[0]
        again = self.evaluate(done, periodic["id"], result="extend", next_due_date=day(30), note="觀察新專案用量")
        self.assertEqual((again["next_evaluation"]["kind"], again["next_evaluation"]["due_date"]), ("periodic", day(30)))
        finished = [e for e in again["evaluations"] if e["status"] == "done"]
        self.assertEqual([(e["kind"], e["result"]) for e in finished], [("first", "keep"), ("periodic", "extend")])
        self.assertEqual(finished[0]["evaluator_name"], "陳主管")

    # ── V1-S3 評估 ──

    def test_evaluation_answers_are_checked(self):
        item = self.active_long(seats=2)
        evaluation = self.open_evaluations(item)[0]
        cases = [
            ({"actual_usage": ""}, "請選擇實際使用情形"),
            ({"quota_shortage": "maybe"}, "請選擇是否遇到額度或功能不足"),
            ({"unmet_needs": ""}, "請選擇是否仍有未滿足的使用需求"),
            ({"result": ""}, "請選擇評估結果"),
            ({"suggested_seats": 3}, "應等於目前核定的 2 席"),
            ({"result": "increase", "suggested_seats": 2, "note": "x"}, "要大於目前核定的 2 席"),
            ({"result": "decrease", "suggested_seats": 0, "note": "x"}, "要在 1～1 之間"),
            ({"actual_usage": "no_data"}, "請在評估說明寫明判斷依據"),
            ({"result": "decrease", "suggested_seats": 1}, "請在評估說明寫明調整原因"),
            ({"result": "extend", "note": "x"}, "請填寫延長觀察後的下次評估日期"),
            ({"result": "extend", "note": "x", "next_due_date": day(0)}, "要晚於今天"),
        ]
        for changes, message in cases:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                self.evaluate(item, evaluation["id"], **changes)

    def test_seat_changes_wait_until_the_purchase_or_cancellation_is_confirmed(self):
        item = self.active_long(seats=2)
        for username in ("E0001", "E0002"):
            item = self.act(ai_evaluations.assign_seat, item["id"], {"username": username})
        evaluation = self.open_evaluations(item)[0]
        increased = self.evaluate(item, evaluation["id"], result="increase", suggested_seats=3, note="新同仁加入")
        self.assertEqual(increased["approved_seats"], 2, "評估後還沒採購，不提前改核定數")
        self.assertIn("seat_action", increased["attention"])
        done = self.act(ai_evaluations.confirm_seat_change, item["id"], evaluation["id"], {"action": "done", "note": "已加購"})
        self.assertEqual(done["approved_seats"], 3)
        self.assertNotIn("seat_action", done["attention"])
        seat_log = next(entry for entry in done["timeline"] if entry["title"].startswith("席位調整完成"))
        self.assertEqual((seat_log["before"], seat_log["after"]), ("2 席", "3 席"))
        with self.assertRaisesRegex(ValueError, "已經處理過"):
            self.act(ai_evaluations.confirm_seat_change, item["id"], evaluation["id"], {"action": "done"})
        anomaly = self.act(ai_evaluations.create_anomaly, item["id"], {"reason": "staffing", "note": "兩人調職"})
        anomaly_id = next(e["id"] for e in self.open_evaluations(anomaly) if e["kind"] == "anomaly")
        decreased = self.evaluate(anomaly, anomaly_id, result="decrease", suggested_seats=1, note="只剩一人使用")
        with self.assertRaisesRegex(ValueError, "已指派 2 人，多於調整後的 1 席"):
            self.act(ai_evaluations.confirm_seat_change, item["id"], anomaly_id, {"action": "done"})
        with self.assertRaisesRegex(ValueError, "決定不調整時，請寫明原因"):
            self.act(ai_evaluations.confirm_seat_change, item["id"], anomaly_id, {"action": "dropped"})
        dropped = self.act(ai_evaluations.confirm_seat_change, decreased["id"], anomaly_id, {"action": "dropped", "note": "另一人會接手"})
        self.assertEqual(dropped["approved_seats"], 3)

    def test_trial_extend_then_continue_on_the_regular_cycle(self):
        item = self.create_long()
        approved = self.review(item, "trial_approve", approved_seats="3", trial_start=day(0), trial_end=day(30), next_evaluation_date=day(30))
        trial = self.open_evaluations(approved)[0]
        extended = self.evaluate(approved, trial["id"], result="extend", next_due_date=day(45), note="延長試行兩週")
        self.assertEqual((extended["next_evaluation"]["kind"], extended["next_evaluation"]["due_date"]), ("trial", day(45)))
        again = self.evaluate(extended, self.open_evaluations(extended)[0]["id"])
        self.assertEqual((again["next_evaluation"]["kind"], again["next_evaluation"]["due_date"]), ("periodic", day(90)))

    def test_short_cases_are_evaluated_at_the_end_and_can_be_extended_or_made_long(self):
        item = self.review(self.create(), "full_approve")
        self.assertEqual((item["next_evaluation"]["kind"], item["next_evaluation"]["due_date"]), ("short_end", day(60)))
        with self.assertRaisesRegex(ValueError, "請寫明調整原因"):
            self.act(ai_evaluations.adjust_period, item["id"], {"end_date": day(90)})
        extended = self.act(ai_evaluations.adjust_period, item["id"], {"end_date": day(90), "note": "專案延長"})
        self.assertEqual(extended["next_evaluation"]["due_date"], day(90))
        self.assertIn("改為短期到期評估", extended["auto_changes"][0])
        long = self.act(ai_evaluations.adjust_period, item["id"], {"end_date": day(400), "application_type": "long", "note": "轉長期"})
        self.assertIsNone(long["next_evaluation"], "轉長期後要等實際啟用日")
        self.assertIn("系統取消短期到期評估", long["auto_changes"][0])
        dated = self.act(ai_evaluations.update_service_dates, item["id"], {"activated_on": day(0)})
        self.assertEqual((dated["next_evaluation"]["kind"], dated["next_evaluation"]["due_date"]), ("first", day(30)))
        other = self.review(self.create(), "full_approve")
        done = self.evaluate(other, self.open_evaluations(other)[0]["id"])
        self.assertIsNone(done["next_evaluation"], "短期案件到期評估完成後不套用 90 天週期")

    def test_termination_is_confirmed_before_tracking_stops(self):
        item = self.act(ai_evaluations.assign_seat, self.active_long()["id"], {"username": "E0001"})
        first = self.open_evaluations(item)[0]
        terminated = self.evaluate(item, first["id"], result="terminate", note="三個月未使用")
        self.assertIn("terminate", terminated["attention"])
        self.assertEqual(self.open_evaluations(terminated), [], "等確認時不排下一次評估")
        self.assertEqual(terminated["approved_seats"], 2, "還沒確認前不改核定數")
        with self.assertRaisesRegex(ValueError, "請先解除所有授權人員"):
            self.act(ai_evaluations.confirm_seat_change, item["id"], first["id"], {"action": "done"})
        self.act(ai_evaluations.release_seat, item["id"], item["assignments"][0]["id"], {})
        ended = self.act(ai_evaluations.confirm_seat_change, item["id"], first["id"], {"action": "done", "note": "已向供應商取消"})
        self.assertEqual((ended["approved_seats"], ended["service_ended_on"]), (0, TODAY.isoformat()))
        self.assertFalse(ended["can_manage"])
        self.assertIsNone(ended["next_evaluation"])
        with self.assertRaisesRegex(ValueError, "只有核准後"):
            self.act(ai_evaluations.create_anomaly, item["id"], {"reason": "unused"})

    def test_deciding_to_keep_using_continues_the_cycle(self):
        item = self.active_long()
        first = self.open_evaluations(item)[0]
        self.evaluate(item, first["id"], result="terminate", note="可能不再需要")
        kept = self.act(ai_evaluations.confirm_seat_change, item["id"], first["id"], {"action": "dropped", "note": "新專案還要用"})
        self.assertEqual((kept["next_evaluation"]["kind"], kept["next_evaluation"]["due_date"]), ("periodic", day(90)))
        self.assertNotIn("terminate", kept["attention"])
        self.assertEqual(kept["service_ended_on"], "")

    # ── V1-S4 續訂、異常評估、提醒 ──

    def test_renewal_evaluation_uses_30_days_before_expiry_or_an_earlier_cancel_deadline(self):
        item = self.active_long()
        for body, message in (
            ({"activated_on": "", "subscription_end": day(100)}, "只能更正日期，不能清空"),
            ({"activated_on": day(-5), "cancel_deadline": day(50)}, "請先填寫訂閱到期日"),
            ({"activated_on": day(-5), "subscription_end": day(100), "cancel_deadline": day(101)}, "不可晚於訂閱到期日"),
            ({"activated_on": day(-5)}, "日期都沒有變更"),
        ):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, message):
                self.act(ai_evaluations.update_service_dates, item["id"], body)
        dated = self.act(ai_evaluations.update_service_dates, item["id"], {"activated_on": day(-5), "subscription_end": day(100)})
        renewal = next(e for e in self.open_evaluations(dated) if e["kind"] == "renewal")
        self.assertEqual(renewal["due_date"], day(70))
        earlier = self.act(ai_evaluations.update_service_dates, item["id"],
                           {"activated_on": day(-5), "subscription_end": day(100), "cancel_deadline": day(50)})
        renewal = next(e for e in self.open_evaluations(earlier) if e["kind"] == "renewal")
        self.assertEqual(renewal["due_date"], day(50))
        self.assertIn("已知取消期限", renewal["basis"])
        self.assertEqual(len(earlier["auto_changes"]), 1, "同一次續訂評估改期，不另外新增")
        self.assertIn("renewal", earlier["attention"])
        done = self.evaluate(earlier, renewal["id"], note="續訂一年")
        self.assertFalse([e for e in self.open_evaluations(done) if e["kind"] == "renewal"], "同一個到期日只評估一次")
        next_year = self.act(ai_evaluations.update_service_dates, item["id"], {"activated_on": day(-5), "subscription_end": day(465)})
        self.assertEqual(next(e for e in self.open_evaluations(next_year) if e["kind"] == "renewal")["due_date"], day(435))

    def test_anomaly_evaluations_are_created_by_hand(self):
        item = self.active_long()
        with self.assertRaisesRegex(ValueError, "請寫明說明"):
            self.act(ai_evaluations.create_anomaly, item["id"], {"reason": "other"})
        with self.assertRaisesRegex(ValueError, "不可早於今天"):
            self.act(ai_evaluations.create_anomaly, item["id"], {"reason": "unused", "due_date": day(-1)})
        created = self.act(ai_evaluations.create_anomaly, item["id"], {"reason": "ended", "note": "專案結束"})
        anomaly = next(e for e in self.open_evaluations(created) if e["kind"] == "anomaly")
        self.assertEqual((anomaly["due_date"], anomaly["reason_label"]), (day(0), "需求終止"))
        extended = self.evaluate(created, anomaly["id"], result="extend", next_due_date=day(14), note="兩週後再看")
        self.assertEqual([e["due_date"] for e in self.open_evaluations(extended) if e["kind"] == "anomaly"], [day(14)])

    def run_reminders(self, on, *, send=True, admins=("a0001", "a0002")):
        sent = []
        with patch.object(requester_names, "admin_usernames", return_value=None if admins is None else list(admins)), \
                patch.object(notification_client, "_send", side_effect=lambda body: sent.append(body) or send):
            result = evaluation_reminders.run_once(on)
        return result, sent

    def test_admins_are_reminded_7_days_before_and_again_when_overdue(self):
        notification_client.ENABLED, notification_client.CLIENT_SECRET = True, "secret"
        item = self.active_long(activated=-23)  # 首次評估在 7 天後
        due = self.open_evaluations(item)[0]
        self.assertEqual(due["due_date"], day(7))
        result, sent = self.run_reminders(TODAY - timedelta(days=1))
        self.assertEqual((result["notices"], sent), (0, []), "還沒到評估日前 7 天")
        result, sent = self.run_reminders(TODAY)
        self.assertEqual((result["notices"], result["sent"]), (1, 1))
        self.assertEqual(sorted(body["username"] for body in sent), ["a0001", "a0002"])
        self.assertEqual({body["category"] for body in sent}, {"ai_evaluation_due"})
        self.assertEqual(sent[0]["target_path"], f"/?ai={item['id']}")
        self.assertEqual(self.run_reminders(TODAY)[1], [], "同一次評估只提醒一次")
        result, sent = self.run_reminders(TODAY + timedelta(days=8))
        self.assertEqual({body["category"] for body in sent}, {"ai_evaluation_overdue"})
        bell = [n for n in app.get_notifications(ADMIN) if n["kind"] == "ai-admin"]
        self.assertEqual([n["title"] for n in bell], ["付費 AI 工具首次評估已逾期", "付費 AI 工具首次評估即將到期"])
        self.assertEqual(app.get_notifications(USER), [n for n in app.get_notifications(USER) if n["kind"] != "ai-admin"])
        self.assertFalse(app.ai_read(ai_evaluations.mark_admin_notice_read, bell[0]["id"], USER))
        self.assertTrue(app.ai_read(ai_evaluations.mark_admin_notice_read, bell[0]["id"], ADMIN))
        self.assertTrue(next(n for n in app.get_notifications(ADMIN) if n["id"] == bell[0]["id"] and n["kind"] == "ai-admin")["is_read"])
        with patch.object(ai_evaluations, "today", return_value=TODAY + timedelta(days=8)):
            listing = app.ai_read(ai_tools.list_applications, {"evaluation": ["overdue"]}, ADMIN)
        self.assertEqual([x["id"] for x in listing["items"]], [item["id"]], "通知之外，清單也持續標示逾期")
        self.assertEqual(listing["stats"]["overdue"], 1)

    def test_reminder_failures_are_kept_and_retried(self):
        notification_client.ENABLED, notification_client.CLIENT_SECRET = True, "secret"
        item = self.active_long(activated=-25)
        result, _ = self.run_reminders(TODAY, admins=None)
        self.assertEqual(result["failed"], 1)
        evaluation = self.open_evaluations(self.get(item["id"]))[0]
        self.assertEqual((evaluation["reminder_sent_at"], evaluation["reminder_error"]), ("", "取不到管理部名單（中央 IAM 連不上），稍後再試"))
        result, sent = self.run_reminders(TODAY, send=False)
        self.assertEqual((result["notices"], result["failed"], len(sent)), (0, 1, 2), "站內通知只建一次，中央通知會重試")
        result, sent = self.run_reminders(TODAY)
        self.assertEqual(result["sent"], 1)
        self.assertEqual({body["external_ref"] for body in sent},
                         {f"ai-evaluation-due:{evaluation['id']}:{evaluation['due_date']}:{u}" for u in ("a0001", "a0002")},
                         "重試用同一個 external_ref，中央 IAM 不會重複通知")
        self.assertEqual(self.open_evaluations(self.get(item["id"]))[0]["reminder_error"], "")

    def test_without_central_notifications_only_the_bell_is_used(self):
        item = self.active_long(activated=-25)
        result, sent = self.run_reminders(TODAY)
        self.assertEqual((result["notices"], sent), (1, []))
        evaluation = self.open_evaluations(self.get(item["id"]))[0]
        self.assertTrue(evaluation["reminder_sent_at"])
        self.assertEqual(evaluation["reminder_error"], evaluation_reminders.CENTRAL_OFF)

    def test_evaluation_and_renewal_dates_go_only_to_admin_calendars(self):
        item = self.active_long()
        self.act(ai_evaluations.update_service_dates, item["id"], {"activated_on": day(-5), "subscription_end": day(100), "cancel_deadline": day(50)})
        with patch.object(requester_names, "admin_usernames", return_value=["a0001"]):
            entries = calendar_sync.desired_entries()
        admin = [e for e in entries if e["username"] == "a0001"]
        self.assertEqual({e["date"] for e in admin}, {day(25), day(50), day(100)})
        self.assertTrue(all(e["path"] == f"/?ai={item['id']}" and e["title"].startswith("【AI 工具】") for e in admin))
        self.assertFalse(any("評估" in e["title"] or "訂閱" in e["title"] for e in entries if e["username"] == "e0001"),
                         "申請人只看到自己的使用期間")
        with patch.object(requester_names, "admin_usernames", return_value=None), \
                patch.object(notification_client, "CLIENT_SECRET", "secret"), \
                patch.object(notification_client, "_post_json") as post:
            calendar_sync.reset_for_tests()
            result = calendar_sync.run_once()
        self.assertFalse(result["ok"])
        post.assert_not_called()  # 名單取不到時整批不送，不會把管理部的行程誤刪

    # ── V1-S5 管理清單與明細 ──

    def test_admin_list_shows_requested_approved_assigned_and_next_evaluation(self):
        item = self.active_long(seats=2)
        self.act(ai_evaluations.assign_seat, item["id"], {"username": "E0001"})
        self.review(self.create(), "reject", review_comment="不符資格")
        listing = app.ai_read(ai_tools.list_applications, {}, ADMIN)
        row = next(x for x in listing["items"] if x["id"] == item["id"])
        self.assertEqual((row["expected_users"], row["approved_seats"], row["assigned_count"]), (3, 2, 1))
        self.assertEqual(row["next_evaluation"]["due_date"], day(25))
        only = app.ai_read(ai_tools.list_applications, {"decision": ["reject"]}, ADMIN)["items"]
        self.assertEqual([x["decision"] for x in only], ["reject"])
        exported = list(csv.reader(io.StringIO(app.ai_read(ai_tools.export_csv, {}, ADMIN).decode("utf-8-sig"))))
        header = exported[0]
        line = next(r for r in exported if r[0] == item["application_no"])
        self.assertEqual([line[header.index(name)] for name in ("申請人數", "核定席位", "已指派人數", "下次評估日期", "審核結果")],
                         ["3", "2", "1", day(25), "部分核准"])
        self.assertEqual(line[header.index("付費方案申請原因")], "免費版使用額度不足、免費版功能無法滿足業務需求")
        mine = app.ai_read(ai_tools.list_applications, {}, USER)["items"][0]
        self.assertNotIn("attention", mine)

    def test_applicant_sees_results_but_not_internal_notes(self):
        item = self.active_long(seats=2)
        evaluation = self.open_evaluations(item)[0]
        self.evaluate(item, evaluation["id"], result="increase", suggested_seats=3, note="使用量穩定成長", internal_note="供應商報價待確認")
        mine = self.get(item["id"], USER)
        self.assertEqual([(e["result_label"], e["note"]) for e in mine["evaluations"]], [("增加席位", "使用量穩定成長")])
        self.assertNotIn("internal_note", mine["evaluations"][0])
        self.assertFalse(any(entry["auto"] for entry in mine["timeline"]), "排程細節只有管理部看得到")
        self.assertEqual(mine["subscription_end"], "")
        self.assertEqual(self.get(item["id"])["evaluations"][0]["internal_note"], "供應商報價待確認")

    def test_http_routes_for_seats_evaluations_and_people(self):
        item = self.active_long(seats=2)
        user, admin = self.serve_as(USER), None
        self.assertEqual(self.call(user, "GET", "/api/ai/people")[0], 403)
        self.assertEqual(self.call(user, "POST", f"/api/ai/applications/{item['id']}/assignments", {"username": "E0001"})[0], 403)
        admin = self.serve_as(ADMIN)
        status, _, body = self.call(admin, "GET", "/api/ai/people")
        self.assertEqual((status, [p["username"] for p in json.loads(body)["items"]]), (200, ["E0001", "E0002", "E0004", "A0001"]))
        status, _, body = self.call(admin, "POST", f"/api/ai/applications/{item['id']}/assignments", {"username": "E0001"})
        self.assertEqual((status, json.loads(body)["assigned_count"]), (200, 1))
        evaluation = self.open_evaluations(item)[0]
        status, _, body = self.call(admin, "POST", f"/api/ai/applications/{item['id']}/evaluations/{evaluation['id']}/complete",
                                    {"actual_usage": "normal", "quota_shortage": "no", "unmet_needs": "no", "result": "keep", "suggested_seats": 9})
        self.assertEqual((status, "應等於目前核定的 2 席" in json.loads(body)["error"]), (400, True))
        self.assertEqual(self.call(admin, "POST", f"/api/ai/applications/{item['id']}/evaluations/{evaluation['id']}/nothing", {})[0], 404)
        self.people = None
        self.assertEqual(self.call(admin, "GET", "/api/ai/people")[0], 503)

    def serve_as(self, user):
        patcher = patch.object(app, "current_user", return_value=user)
        patcher.start()
        self.addCleanup(patcher.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return f"http://127.0.0.1:{server.server_address[1]}"

    def call(self, base, method, path, body=None):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        request = urllib.request.Request(f"{base}{path}", data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()


if __name__ == "__main__":
    unittest.main()
