import json
import subprocess
import sys
import unittest
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]


class KnowledgeBulkWriteTests(unittest.TestCase):
    """RAG 管理頁把一個檔案切成數段、一次寫進會議系統的知識庫。跑真正的函式與路由、寫真正的檔案；
    app 套件匯入時就會讀資料夾設定並啟動背景執行緒，所以放在獨立行程。"""

    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [sys.executable, str(MEETING_DIR / "tests" / "e2e_knowledge_bulk.py")],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=str(MEETING_DIR),
        )
        marker = "E2E_REPORT:"
        if marker not in completed.stdout:
            raise AssertionError(f"端對端腳本沒有產生報告：\n{completed.stderr[-2000:]}")
        cls.report = json.loads(completed.stdout.split(marker, 1)[1])

    def test_every_segment_becomes_one_rules_record_with_the_source_file_in_the_note(self):
        result = self.report["created"]
        self.assertEqual((result["created"], result["count"], result["message"]), (3, 3, "✅ 已新增 3 筆知識"))
        self.assertEqual(result["categories"], ["rules"])
        self.assertEqual(result["statuses"], ["active"])
        self.assertEqual(result["notes"], ["由檔案「請假辦法.docx」匯入"])
        self.assertEqual(result["terms"], ["請假辦法 › 第一章 總則", "請假辦法 › 第二章 病假", "請假辦法 › 第三章 事假"])
        self.assertTrue(result["ids_unique"])

    def test_one_bad_record_means_nothing_is_written(self):
        for key in ("atomic_blank_definition", "atomic_bad_category", "atomic_blank_term", "too_many"):
            with self.subTest(key):
                result = self.report[key]
                self.assertEqual(result["created"], 0)
                self.assertTrue(result["message"].startswith("❌"), result["message"])
                self.assertTrue(result["unchanged"], "整批不寫，不留下半份")
        self.assertIn("第 2 筆", self.report["atomic_blank_definition"]["message"])
        self.assertEqual(self.report["empty"]["created"], 0)

    def test_putting_the_same_file_in_again_updates_instead_of_duplicating(self):
        result = self.report["reupload"]
        self.assertEqual(result["count"], 3, "同分類同標題的段落更新，不重複新增")
        self.assertEqual(result["definition"], "三天以上需主管核准，並於事後補單。")

    def test_a_big_batch_written_in_the_same_millisecond_never_collides(self):
        self.assertEqual(self.report["many"]["created"], 120)
        self.assertEqual(self.report["many"]["count"], 3 + 120)
        self.assertTrue(self.report["many"]["ids_unique"])

    def test_the_internal_route_checks_the_key_and_the_body_and_audits_the_write(self):
        route = self.report["route"]
        self.assertEqual((route["no_key"], route["wrong_key"], route["no_actor"], route["records_not_a_list"]), (401, 401, 400, 400))
        self.assertEqual(route["bad_record"]["status"], 400)
        self.assertIn("第 2 筆", route["bad_record"]["detail"])
        self.assertTrue(route["bad_record"]["unchanged"])
        self.assertEqual(route["ok"]["status"], 200)
        self.assertEqual(route["ok"]["added"], 2)
        self.assertIn("已新增 2 筆知識", route["ok"]["body"]["message"])
        self.assertTrue(route["audited"])

    def test_writes_finish_while_embeddings_and_mirroring_wait(self):
        result = self.report["slow_index"]
        self.assertEqual(result["status"], [200] * 4)
        self.assertEqual(result["generation"], [None] * 4)
        self.assertTrue(all("正本已更新" in message and "背景同步" in message for message in result["messages"]))
        self.assertEqual(result["source"], {"索引延遲測試": "修改後"})
        self.assertEqual(result["pending_requests"], 1, "同一工作區只有一條推送在進行")

    def test_mirror_retries_from_current_source_after_timeout(self):
        result = self.report["slow_index"]
        self.assertTrue(result["retried_latest"])
        self.assertEqual(result["snapshots"][0], {"索引延遲測試": "說明內容"})
        self.assertEqual(result["snapshots"][1], result["source"])


if __name__ == "__main__":
    unittest.main()
