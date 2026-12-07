import json
import subprocess
import sys
import unittest
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]

WORKSPACE_TEXT = "示範詞條說明"
DOCUMENT_TEXT = "請假三天以上需主管核准"


class DocumentKnowledgeTests(unittest.TestCase):
    """跑真正的 build_knowledge_context，只把最外面的網路（IAM、RAG）換成假的。
    app 套件匯入時就會讀資料夾設定並啟動背景執行緒，所以放在獨立行程。"""

    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [sys.executable, str(MEETING_DIR / "tests" / "e2e_document_knowledge.py")],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=str(MEETING_DIR),
        )
        marker = "E2E_REPORT:"
        if marker not in completed.stdout:
            raise AssertionError(f"端對端腳本沒有產生報告：\n{completed.stderr[-2000:]}")
        cls.report = json.loads(completed.stdout.split(marker, 1)[1])

    def test_opened_document_knowledge_is_added_after_the_workspace_knowledge(self):
        result = self.report["opened"]
        self.assertIn(WORKSPACE_TEXT, result["text"])
        self.assertIn(DOCUMENT_TEXT, result["text"])
        self.assertIn("# Reference Documents", result["text"])
        self.assertIn("請假辦法（規章制度）", result["text"], "標題帶出處：哪個文件、哪個知識庫")
        self.assertLess(result["text"].index(WORKSPACE_TEXT), result["text"].index(DOCUMENT_TEXT))
        self.assertEqual(result["events"], ["本次參考了文件知識庫：規章制度（1 段）。"])
        self.assertTrue(any(stage == "文件知識庫查詢" for stage, _detail in result["stages"]))

    def test_only_the_rag_built_knowledge_bases_are_queried(self):
        post, = self.report["opened"]["document_posts"]
        self.assertEqual(post["collection_ids"], ["doc-1"], "其他 workspace 與寫作風格知識庫雖然也開放給會議系統，但不能混進來")
        self.assertEqual(post["top_k"], 5)
        self.assertNotIn("min_score", post, "相關度門檻沒設就不送，不憑感覺猜")
        self.assertTrue(post["max_context_chars"])

    def test_nothing_opened_means_no_query_and_no_trace(self):
        result = self.report["not_opened"]
        self.assertEqual(result["document_posts"], [])
        self.assertNotIn("Reference Documents", result["text"])
        self.assertIn(WORKSPACE_TEXT, result["text"])
        self.assertEqual(result["events"], [])
        self.assertFalse(any(stage == "文件知識庫查詢" for stage, _detail in result["stages"]))

    def test_a_failing_document_query_never_disturbs_the_workspace_knowledge(self):
        result = self.report["document_error"]
        self.assertIn(WORKSPACE_TEXT, result["text"])
        self.assertNotIn("Reference Documents", result["text"])
        self.assertEqual(len(result["events"]), 1)
        self.assertTrue(result["events"][0].startswith("本次未套用文件知識庫（原因：error:"))
        self.assertIn("500", result["events"][0])

    def test_no_relevant_content_and_unfinished_index_are_reported_not_applied(self):
        for key, reason in (("no_answer", "沒有和這場會議相關的內容"), ("not_ready", "索引還沒完成")):
            with self.subTest(key):
                result = self.report[key]
                self.assertIn(WORKSPACE_TEXT, result["text"])
                self.assertNotIn("Reference Documents", result["text"])
                self.assertEqual(result["events"], [f"本次未套用文件知識庫（原因：{reason}）。"])

    def test_an_unresolved_workspace_does_not_block_the_document_knowledge(self):
        result = self.report["workspace_unresolved"]
        self.assertIn("本次未套用知識庫：使用者未被授權存取此知識庫", result["text"])
        self.assertIn(DOCUMENT_TEXT, result["text"])

    def test_no_login_marker_or_knowledge_base_switched_off_means_no_network_at_all(self):
        self.assertEqual(self.report["no_session"]["document_posts"], [])
        self.assertNotIn("Reference Documents", self.report["no_session"]["text"])
        off = self.report["knowledge_base_off"]
        self.assertEqual((off["post_count"], off["document_posts"]), (0, []))
        self.assertEqual(off["text"], "（本次未啟用 knowledge_base。）")


if __name__ == "__main__":
    unittest.main()
