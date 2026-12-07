import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path


MEETING_DIR = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("term_matching", MEETING_DIR / "app" / "term_matching.py")
tm = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(tm)


@unittest.skipUnless(tm.phonetic_available(), "需要 pypinyin（中文發音比對）")
class KnowledgeAssistedCleaningPipelineTests(unittest.TestCase):
    """跑完整的 process_meeting_audio（假的語音辨識與假的 LLM；LLM 會照提示修正）。
    app 套件匯入時就會讀資料夾設定並啟動背景執行緒，所以放在獨立行程執行。"""

    @classmethod
    def setUpClass(cls):
        completed = subprocess.run(
            [sys.executable, str(MEETING_DIR / "tests" / "e2e_kb_assist.py")],
            capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=str(MEETING_DIR),
        )
        marker = "E2E_REPORT:"
        if marker not in completed.stdout:
            raise AssertionError(f"端對端腳本沒有產生報告：\n{completed.stderr[-2000:]}")
        cls.report = json.loads(completed.stdout.split(marker, 1)[1])

    def test_only_suggestions_become_hints_and_the_ai_is_told_not_to_change_them(self):
        prompt = self.report["with_kb"]["cleaning_prompt"]
        self.assertTrue(self.report["with_kb"]["finished"])
        self.assertIn("## 本段需要特別檢查的句子", prompt)
        self.assertLess(prompt.index("## 本段需要特別檢查的句子"), prompt.index("當前 chunk ID"))
        self.assertNotIn("{{MISHEARING_HINTS}}", prompt)
        self.assertIn("不要改寫這些句子裡被點名的詞", prompt)
        self.assertIn("「Orocle」唸起來像知識庫的「Oracle」", prompt)
        self.assertIn("「代辦事項」唸起來像知識庫的「待辦事項」", prompt)
        self.assertIn("Oracle：甲骨文公司", prompt)                                   # 詞條定義一起提供
        self.assertIn("（辨識信心低）", prompt)
        self.assertIn("（語意不明）", prompt)
        self.assertNotIn("權限矩陣的部分要在十月完成」（", prompt)                     # 正確的句子不在提示裡
        # 確定的（登錄過的別名）整理前就換好了，AI 看到的已經是正確寫法，不再當成提示
        self.assertIn("報表是用 SQL 去撈資料", prompt)
        self.assertNotIn("SEQUEL", prompt)

    def test_certain_corrections_are_applied_and_suggestions_are_left_alone(self):
        report = self.report["with_kb"]
        lines = report["cleaned"].splitlines()
        self.assertEqual(lines[0], "[00:00:00 - 00:00:05] 報表是用 SQL 去撈資料，主要從 Orocle 那邊匯出來")
        self.assertIn("接下來是代辦事項", report["cleaned"])             # 假 LLM 硬改成「待辦事項」，被系統換回來
        self.assertNotIn("待辦事項", report["cleaned"])
        self.assertIn("## 知識庫校正保護", report["correction_notes"])
        summary = report["summary"]
        self.assertEqual(summary["counts"], {"changed": 1})            # 只記錄系統實際改了的：登錄過的別名 SEQUEL
        self.assertEqual([(item["span"], item["term"], item["time"]) for item in summary["items"]], [("SEQUEL", "SQL", "00:00:00")])
        self.assertEqual(summary["items"][0]["context"], "報表是用 SEQUEL 去撈資料，主要從 Orocle 那邊匯出來")
        self.assertIn("知識庫校正：自動修正 1 處", report["run_summary"])
        self.assertIn("知識庫誤聽詞比對", report["timings"])

    def test_flagged_sentences_without_evidence_are_not_rewritten(self):
        cleaned = self.report["with_kb"]["cleaned"]
        self.assertIn("那個資料科北運的演練下週要排", cleaned)         # 辨識信心低但沒有依據：只標出，不亂改
        self.assertIn("好的，今天就到這裡", cleaned)                    # AI 標為語意不明：同上

    def test_results_section_is_only_a_reminder_of_what_was_changed(self):
        html = self.report["section_html"]
        self.assertIn("<strong>1</strong> 處已登錄的常見誤聽", html)
        self.assertIn("SEQUEL", html)
        self.assertIn("<strong>SQL</strong>", html)
        self.assertIn("報表是用 SEQUEL 去撈資料", html)                  # 原句
        self.assertIn("請自行修改會議紀錄", html)
        self.assertIn("原始逐字稿不會被更動", html)
        for gone in ("<form", "<input", "<button", "重新產生", "不再提示", "建議，未套用", "Orocle →", "Oracle", "代辦事項"):
            self.assertNotIn(gone, html)                              # 沒有表單、沒有勾選，也不列沒被改的建議（原句裡出現 Orocle 不算）

    def test_no_knowledge_base_means_no_assist(self):
        report = self.report["without_kb"]
        self.assertTrue(report["finished"])
        self.assertNotIn("本段需要特別檢查的句子", report["cleaning_prompt"])
        self.assertNotIn("{{MISHEARING_HINTS}}", report["cleaning_prompt"])
        self.assertFalse(report["summary_file_exists"])
        self.assertIn("SEQUEL", report["cleaned"])

    def test_unauthorized_rag_user_gets_no_local_knowledge(self):
        report = self.report["remote_unauthorized"]
        self.assertTrue(report["finished"])
        self.assertNotIn("本段需要特別檢查的句子", report["cleaning_prompt"])
        self.assertFalse(report["summary_file_exists"])
        self.assertIn("SEQUEL", report["cleaned"])

    def test_asr_hotwords_list_terms_only(self):
        self.assertEqual(self.report["hotwords"], "SQL、Oracle、待辦事項、權限矩陣、資料庫備援")


if __name__ == "__main__":
    unittest.main()
