import json
import subprocess
import sys
import unittest
from pathlib import Path


MEETING_DIR = Path(__file__).resolve().parents[1]


class MinutesStyleLearningPipelineTests(unittest.TestCase):
    """跑完整的 process_meeting_audio（假的語音辨識與假的 LLM），再繳交最終版、學習、
    下一場會議帶入學到的寫法。app 套件匯入時就會讀資料夾設定並啟動背景執行緒，所以放在獨立行程。"""

    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [sys.executable, str(MEETING_DIR / "tests" / "e2e_minutes_style.py")],
            capture_output=True, text=True, encoding="utf-8", timeout=400, cwd=str(MEETING_DIR),
        )
        marker = "E2E_REPORT:"
        if marker not in completed.stdout:
            raise AssertionError(f"端對端腳本沒有產生報告：\n{completed.stderr[-2000:]}")
        cls.report = json.loads(completed.stdout.split(marker, 1)[1])

    def test_nothing_learned_yet_leaves_the_prompt_untouched(self):
        first = self.report["first"]
        self.assertFalse(first["has_style"])
        self.assertFalse(first["placeholder_left"])
        self.assertIsNone(first["used"])
        self.assertTrue(first["summary_line"])
        self.assertTrue(first["before_clusters"])

    def test_submission_is_stored_with_its_text_and_marked_learning(self):
        stored = self.report["stored"]
        self.assertEqual(stored["state"], "learning")
        self.assertEqual(stored["files"], ["final_text.txt", "最終版.txt"])
        self.assertTrue(stored["record_file"])                 # 狀態紀錄放在會被清掉的資料夾之外

    def test_learning_compares_both_versions_and_keeps_only_safe_style_rules(self):
        learned = self.report["learned"]
        self.assertEqual(learned["state"], "learned")
        self.assertTrue(learned["prompt_has_system"])
        self.assertTrue(learned["prompt_has_final"])
        self.assertTrue(learned["prompt_current_rules_empty"])
        # 指令式、抄會議內容、要求改章節的三條都被丟掉
        self.assertEqual(learned["rules"], ["摘要使用書面語，開頭寫「經討論」", "決議事項一律條列，每項一行"])
        self.assertEqual(learned["summary"], "摘要改成書面語，決議改成條列")
        entry = learned["entries"][0]
        self.assertEqual((entry["rules"], entry["enabled"], entry["submitted_by"]), (learned["rules"], True, "tester"))
        self.assertEqual(learned["record_state"], "learned")

    def test_learned_rules_are_pushed_to_rag(self):
        learned = self.report["learned"]
        self.assertEqual(learned["pushes"][0]["workspace"], "default")
        self.assertEqual(learned["pushes"][0]["rules"], learned["rules"])
        self.assertEqual(learned["pushes"][0]["entries"], 1)

    def test_the_next_meeting_uses_the_rules_only_in_the_final_minutes_prompt(self):
        second = self.report["second"]
        self.assertTrue(second["has_style"])
        self.assertTrue(second["rules_in_prompt"])
        self.assertTrue(second["before_clusters"])
        self.assertTrue(second["guardrail"])                      # 不得新增資訊、不得更動章節標題與欄位
        self.assertFalse(second["placeholder_left"])
        self.assertTrue(second["only_final_prompt"])              # 清洗、事實抽取、議題聚類的提示都沒有
        self.assertEqual(second["used"], self.report["learned"]["rules"])
        self.assertTrue(second["summary_line"])

    def test_an_unchanged_submission_costs_no_llm_call_and_learns_nothing(self):
        unchanged = self.report["unchanged"]
        self.assertEqual(unchanged["state"], "nothing_new")
        self.assertFalse(unchanged["llm_called"])
        self.assertEqual(unchanged["rules"], [])

    def test_resubmitting_the_same_meeting_replaces_instead_of_adding(self):
        resubmitted = self.report["resubmitted"]
        self.assertEqual(resubmitted["state"], "learned")
        self.assertEqual(resubmitted["entry_count"], 2)           # 第一場（已取代）＋第二場（沒有修改）
        self.assertEqual(resubmitted["entry_rules"], resubmitted["rules"])

    def test_admin_can_disable_or_delete_and_rag_follows(self):
        disabled = self.report["disabled"]
        self.assertEqual(disabled["effective"], [])
        self.assertEqual(disabled["last_push"], {"workspace": "default", "rules": [], "entries": 0})
        self.assertFalse(self.report["third"]["has_style"])
        self.assertIsNone(self.report["third"]["used"])
        deleted = self.report["deleted"]
        self.assertEqual(len(deleted["entry_ids"]), 1)
        self.assertEqual(deleted["last_push"]["rules"], [])

    def test_failures_are_reported_and_never_touch_what_was_learned(self):
        self.assertEqual(self.report["failed"]["state"], "failed")
        self.assertIn("請稍後重新繳交", self.report["failed"]["message"])
        self.assertTrue(self.report["failed"]["entries_unchanged"])
        self.assertEqual(self.report["garbled"]["state"], "failed")
        self.assertTrue(self.report["garbled"]["entries_unchanged"])
        self.assertEqual(self.report["empty_rules"]["state"], "nothing_new")
        self.assertIn("沒有找到可以學習的通用寫法", self.report["empty_rules"]["message"])

    def test_remote_mode_reads_only_from_rag_and_fails_closed(self):
        remote = self.report["remote"]
        self.assertEqual(remote["rules"], ["遠端通則一，用語偏書面"])      # 取回的內容再過濾一次：指令式與非文字的被丟掉
        self.assertEqual(remote["called"][0], "cid-1")
        self.assertEqual(remote["called"][2], 3)
        for case in ("unauthorized", "no_kb", "error", "not_ready", "no_collection"):
            self.assertEqual(remote[case], [], case)                  # 沒授權、關閉知識庫、失敗、尚未就緒、沒有這個 collection
        self.assertEqual(remote["local_mode"], ["只存在本地檔案的通則"])   # 沒開 RAG 查詢時才讀本地檔案

    def test_submitted_files_are_validated(self):
        errors = self.report["parse_errors"]
        self.assertIn("讀到的文字太少", errors["太短"])
        self.assertIn("不是支援的", errors["不支援"])
        self.assertIn("不是支援的", errors["舊版"])

    def test_rag_document_shape_and_collection_key(self):
        self.assertEqual(len(self.report["document"]), 1)
        document = self.report["document"][0]
        self.assertEqual(document["external_ref"], "minutes-style-guide")
        self.assertEqual(document["content"], "- 通則一\n- 通則二")
        self.assertEqual(document["metadata"]["rules"], ["通則一", "通則二"])
        self.assertEqual(document["chunking_version"], "minutes-style-v1")
        self.assertEqual(self.report["empty_document"], [])           # 沒有通則：推送空的世代，等於清掉
        self.assertTrue(self.report["collection_key"].endswith("-minutes-style"))
        self.assertTrue(self.report["key_differs"])                   # 跟知識庫的 collection 分開


if __name__ == "__main__":
    unittest.main()
