import json
import subprocess
import sys
import unittest
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]


class EmbeddingRetryTests(unittest.TestCase):
    """閘道持續回 502 時（例如算力節點沒有向量模型），向量呼叫只重試幾次。以前跟對話呼叫共用 10 次、約 35 秒的
    重試：存一筆知識就卡 35 秒，RAG 管理頁的代理寫入（逾時 15 秒）顯示失敗，補算向量的背景執行緒還一直占著知識庫的鎖。
    跑真正的呼叫函式，只把網路與睡眠換成假的；app 套件匯入時就會啟動背景執行緒，所以放在獨立行程。"""

    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [sys.executable, str(MEETING_DIR / "tests" / "e2e_embedding_retry.py")],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=str(MEETING_DIR),
        )
        marker = "E2E_REPORT:"
        if marker not in completed.stdout:
            raise AssertionError(f"端對端腳本沒有產生報告：\n{completed.stderr[-2000:]}")
        cls.report = json.loads(completed.stdout.split(marker, 1)[1])

    def test_a_persistent_502_makes_the_embedding_call_give_up_after_a_few_tries(self):
        attempts = self.report["embedding_attempts_setting"]
        self.assertLessEqual(attempts, 3)
        result = self.report["embedding_502"]
        self.assertEqual(result["posts"], attempts)
        self.assertEqual(sum(result["sleeps"]), sum(range(1, attempts)), "只睡 1、2 秒…，不是 35 秒")
        self.assertLessEqual(sum(result["sleeps"]), 3)
        self.assertIsNotNone(result["error"], "重試用完還是失敗就照常拋出，呼叫端接得住")

    def test_the_chat_calls_keep_their_long_retry(self):
        self.assertEqual(self.report["chat_attempts_setting"], 10)
        result = self.report["chat_502"]
        self.assertEqual(result["posts"], 10)
        self.assertEqual(sum(result["sleeps"]), 1 + 2 + 3 + 4 + 5 * 5, "會議分析撐過閘道短暫中斷的行為沒變")

    def test_filling_in_a_records_vector_fails_fast_and_leaves_the_record_untouched(self):
        result = self.report["ensure_record_embedding_502"]
        self.assertEqual(result["posts"], self.report["embedding_attempts_setting"])
        self.assertIsNotNone(result["error"])
        self.assertTrue(self.report["record_has_no_embedding_after_failure"])

    def test_a_healthy_gateway_costs_one_call_and_no_waiting_and_other_errors_are_not_retried(self):
        self.assertEqual((self.report["embedding_ok"]["posts"], self.report["embedding_ok"]["sleeps"], self.report["embedding_ok"]["error"]), (1, [], None))
        self.assertEqual((self.report["embedding_404"]["posts"], self.report["embedding_404"]["sleeps"]), (1, []))
        self.assertIsNotNone(self.report["embedding_404"]["error"])


if __name__ == "__main__":
    unittest.main()
