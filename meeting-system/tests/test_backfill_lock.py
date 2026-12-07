import json
import subprocess
import sys
import unittest
from pathlib import Path

MEETING_DIR = Path(__file__).resolve().parents[1]


class BackfillLockTests(unittest.TestCase):
    """背景補算向量時，呼叫 Ollama（經閘道）的那段時間不能握著知識庫的鎖。
    以前整個補算迴圈都在 update_structured_knowledge() 的鎖裡，閘道回 502 或很慢時，RAG 管理頁的修改與刪除
    全部排隊等鎖，等不到 RAG 代理的 15 秒就回 502。跑真正的函式與真正的檔案，只把最外面的網路換成假的；
    app 套件匯入時就會啟動背景執行緒，所以放在獨立行程。"""

    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [sys.executable, str(MEETING_DIR / "tests" / "e2e_backfill_lock.py")],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=str(MEETING_DIR),
        )
        marker = "E2E_REPORT:"
        if marker not in completed.stdout:
            raise AssertionError(f"端對端腳本沒有產生報告：\n{completed.stderr[-2000:]}")
        cls.report = json.loads(completed.stdout.split(marker, 1)[1])

    def test_a_write_does_not_wait_while_the_vector_is_being_computed(self):
        self.assertTrue(self.report["embedding_started"], "背景補算確實停在算向量的那一步")
        self.assertLess(self.report["write_waited_seconds"], 2, "向量請求還卡著時，寫入不用等（以前要等到它結束）")

    def test_the_computed_vectors_are_written_back_once_they_are_ready(self):
        self.assertTrue(self.report["b_has_embedding"])
        self.assertTrue(self.report["b_hash_matches"], "寫回去的向量對得上目前的文字")

    def test_a_record_edited_while_its_vector_was_computed_is_never_given_the_old_vector(self):
        self.assertTrue(self.report["edited_a_kept_its_new_text"])
        self.assertTrue(self.report["edited_a_did_not_get_the_old_vector"], "文字變了，舊向量不能套上去，留給下一輪補算")
        self.assertTrue(self.report["c_kept"], "算向量期間新增的知識不會被覆蓋掉")

    def test_a_dead_gateway_neither_holds_the_lock_nor_damages_the_knowledge(self):
        result = self.report["failing_gateway"]
        self.assertGreaterEqual(result["embed_calls"], 1)
        self.assertTrue(result["records_intact"])


if __name__ == "__main__":
    unittest.main()
