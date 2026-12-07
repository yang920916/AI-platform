import json
import subprocess
import sys
import unittest
from pathlib import Path


MEETING_DIR = Path(__file__).resolve().parents[1]

# 各種狀態的 payload 要丟給真正的 app.run_lifecycle 函式算；app 套件匯入時就會讀資料夾設定
# 並啟動背景執行緒，所以放在獨立行程裡跑（跟其他需要 app 的測試一樣）。
CASES_SCRIPT = r'''
import json, os, sys, tempfile
work = tempfile.mkdtemp(prefix="meeting-duration-cases-")
for name in ("uploads", "outputs", "run_history", "user_state", "knowledge_base", "context_pack"):
    os.makedirs(os.path.join(work, name), exist_ok=True)
os.environ.update({
    "UPLOAD_DIR": work + "/uploads", "OUTPUT_DIR": work + "/outputs", "RUN_HISTORY_DIR": work + "/run_history",
    "USER_STATE_DIR": work + "/user_state", "KNOWLEDGE_BASE_DIR": work + "/knowledge_base", "CONTEXT_DIR": work + "/context_pack",
    "MEETING_AUDIT_LOG_PATH": work + "/audit.log", "IAM_INTERNAL_URL": "http://127.0.0.1:9", "NOTIFICATION_API_URL": "http://127.0.0.1:9",
})
os.chdir(work)
sys.path.insert(0, sys.argv[1])
import app as meeting
import routes_user

done = {"stage": "8/8 完成", "progress_percent": 100, "started_at": "2026-11-17 09:00:00+08:00", "updated_at": "2026-11-17 09:12:30+08:00"}
out = {}
out["recorded"] = meeting.run_analysis_duration_text({**done, "analysis_seconds": 750.4})
out["recorded_wins_over_timestamps"] = meeting.run_analysis_duration_text({**done, "analysis_seconds": 61})
out["old_record_from_timestamps"] = meeting.run_analysis_duration_text(done)
out["over_an_hour"] = meeting.run_analysis_duration_text({**done, "analysis_seconds": 3723})
out["under_a_minute"] = meeting.run_analysis_duration_text({**done, "analysis_seconds": 8.6})
out["garbage_recorded_falls_back"] = meeting.run_analysis_duration_text({**done, "analysis_seconds": "abc"})
out["no_timestamps"] = meeting.run_analysis_duration_text({"stage": "8/8 完成", "progress_percent": 100})
out["running"] = meeting.run_analysis_duration_text({"stage": "3/8 清洗中", "progress_percent": 40, "started_at": done["started_at"], "analysis_seconds": 5})
out["error"] = meeting.run_analysis_duration_text({**done, "stage": "錯誤", "progress_percent": 0})
out["cancelled"] = meeting.run_analysis_duration_text({**done, "stage": "已取消"})
out["queued"] = meeting.run_analysis_duration_text({"stage": "排隊中", "progress_percent": 0, "started_at": done["started_at"]})

hero_done = routes_user.result_hero_html("週會", "2026-11-17", "例行會議", analysis_duration="12 分 30 秒")
out["hero_done"] = hero_done
out["hero_active"] = routes_user.result_hero_html("週會", active=True, analysis_duration="12 分 30 秒")
out["hero_interrupted"] = routes_user.result_hero_html("週會", interrupted=True, analysis_duration="12 分 30 秒")
out["hero_no_duration"] = routes_user.result_hero_html("週會")
out["hero_escaped"] = routes_user.result_hero_html("週會", analysis_duration="<b>x</b>")
print("CASES:" + json.dumps(out, ensure_ascii=False))
'''


def run_json(args, marker, timeout):
    completed = subprocess.run(
        args, capture_output=True, text=True, encoding="utf-8", timeout=timeout, cwd=str(MEETING_DIR),
    )
    if marker not in completed.stdout:
        raise AssertionError(f"腳本沒有產生報告：\n{completed.stderr[-2000:]}")
    return json.loads(completed.stdout.split(marker, 1)[1].splitlines()[0])


class AnalysisDurationFormattingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = run_json([sys.executable, "-c", CASES_SCRIPT, str(MEETING_DIR)], "CASES:", 120)

    def test_the_recorded_seconds_are_shown_in_minutes_and_seconds(self):
        self.assertEqual(self.cases["recorded"], "12 分 30 秒")
        self.assertEqual(self.cases["under_a_minute"], "0 分 8 秒")
        self.assertEqual(self.cases["over_an_hour"], "1 小時 2 分 3 秒")

    def test_the_recorded_value_wins_over_the_timestamps(self):
        self.assertEqual(self.cases["recorded_wins_over_timestamps"], "1 分 1 秒")

    def test_records_from_before_the_field_existed_use_the_timestamps(self):
        self.assertEqual(self.cases["old_record_from_timestamps"], "12 分 30 秒")
        self.assertEqual(self.cases["garbage_recorded_falls_back"], "12 分 30 秒")

    def test_nothing_is_shown_unless_the_analysis_finished(self):
        for key in ("running", "error", "cancelled", "queued", "no_timestamps"):
            self.assertEqual(self.cases[key], "", key)

    def test_the_result_header_shows_the_duration_only_for_a_finished_analysis(self):
        self.assertIn("分析耗時 12 分 30 秒", self.cases["hero_done"])
        self.assertNotIn("分析耗時", self.cases["hero_active"])
        self.assertNotIn("分析耗時", self.cases["hero_interrupted"])
        self.assertNotIn("分析耗時", self.cases["hero_no_duration"])

    def test_the_duration_text_is_escaped(self):
        self.assertNotIn("<b>x</b>", self.cases["hero_escaped"])
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", self.cases["hero_escaped"])


class AnalysisDurationPipelineTests(unittest.TestCase):
    """跑完整的 process_meeting_audio（假的語音辨識與 LLM），看完成時有沒有記下耗時，
    以及真正的「整理結果」「歷史結果」頁面有沒有把它顯示出來。"""

    @classmethod
    def setUpClass(cls):
        cls.report = run_json([sys.executable, str(MEETING_DIR / "tests" / "e2e_analysis_duration.py")], "E2E_REPORT:", 300)

    def test_a_finished_run_records_how_long_the_analysis_took(self):
        self.assertTrue(self.report["finished"])
        seconds = self.report["metadata"]["analysis_seconds"]
        self.assertIsInstance(seconds, float)
        self.assertGreaterEqual(seconds, 1.2)       # 假的語音辨識睡了 1.2 秒
        self.assertLess(seconds, 120)
        self.assertEqual(self.report["metadata"]["stage"], "8/8 完成")

    def test_the_user_status_file_keeps_it_for_the_results_page(self):
        self.assertEqual(self.report["user_status_analysis_seconds"], self.report["metadata"]["analysis_seconds"])

    def test_the_results_and_history_pages_show_it(self):
        self.assertRegex(self.report["duration_text"], r"^\d+ 分 \d+ 秒$")
        self.assertTrue(self.report["results_page_has_duration"])
        self.assertTrue(self.report["results_page_duration_pill"])
        self.assertTrue(self.report["history_page_has_duration"])


if __name__ == "__main__":
    unittest.main()
