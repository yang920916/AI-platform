import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1] / "app"


def load(name):
    spec = importlib.util.spec_from_file_location(name, APP_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


tm = load("term_matching")
ca = load("cleaning_assist")


def line(text, start="00:00:05", end="00:00:09"):
    return f"[{start} - {end}] {text}"


def hit(text, span, term, start="00:00:05", kind="zh_sound", record_id="r1"):
    return {"line": line(text, start), "time": start, "span": span, "term": term, "category": "glossary",
            "record_id": record_id, "kind": kind, "score": 1.0}


RECORDS = [{"id": "r1", "term": "待辦事項", "definition": "會議中指派、需追蹤完成的行動項目。" * 4, "status": "active", "category": "glossary"}]


class LineHelperTests(unittest.TestCase):
    def test_line_key_and_text(self):
        self.assertEqual(ca.line_key("[00:00:05 -  00:00:09] 你好"), "[00:00:05 - 00:00:09]")
        self.assertEqual(ca.line_text("[00:00:05 - 00:00:09] 你好"), "你好")
        self.assertEqual(ca.line_key("沒有時間戳"), "")
        self.assertEqual(ca.line_text("沒有時間戳"), "沒有時間戳")

    def test_uncertain_terms_from_document(self):
        document = "## chunk_001\n- 詞彙：先輸入東西\n  - 原因：語意不明\n- 詞彙：「巧克力配牛奶」\n- 詞彙：甲\n- 詞彙：先輸入東西\n"
        self.assertEqual(ca.uncertain_terms_from(document), ["先輸入東西", "巧克力配牛奶"])
        self.assertEqual(ca.uncertain_terms_from(""), [])

    def test_inject_block(self):
        self.assertEqual(ca.inject_block("前 {{MISHEARING_HINTS}} 後", "提示"), "前 提示 後")
        self.assertEqual(ca.inject_block("前 {{MISHEARING_HINTS}} 後", ""), "前  後")
        legacy = "規則\n\n當前 chunk ID：chunk_001\n內容"
        self.assertEqual(ca.inject_block(legacy, "提示"), "規則\n\n提示\n\n當前 chunk ID：chunk_001\n內容")
        self.assertEqual(ca.inject_block("沒有標記", "提示"), "提示\n\n沒有標記")
        self.assertEqual(ca.inject_block(legacy, ""), legacy)


class BlockTests(unittest.TestCase):
    def test_no_candidates_means_no_block(self):
        assist = ca.CleaningAssist([hit("先代辦一下", "代辦", "待辦", start="00:09:00")], RECORDS)
        self.assertEqual(assist.block_for_chunk(line("完全沒問題的一句話")), "")
        self.assertEqual(ca.CleaningAssist([], []).block_for_chunk(line("任何內容")), "")

    def test_hint_for_phonetic_hit_includes_definition_and_rules(self):
        chunk = "\n".join([line("先看看進度", "00:00:01"), line("接下來是代辦事項", "00:00:05")])
        assist = ca.CleaningAssist([hit("接下來是代辦事項", "代辦事項", "待辦事項")], RECORDS)
        block = assist.block_for_chunk(chunk)
        self.assertIn("## 本段需要特別檢查的句子", block)
        self.assertIn("不可新增逐字稿沒有說到的資訊", block)
        self.assertIn("不要改寫這些句子裡被點名的詞", block)                            # 完全確定才改：提示只是提醒
        self.assertIn("列入 correction_notes 的「疑似修正」", block)
        self.assertNotIn("改成正確寫法", block)
        self.assertIn("[00:00:05 - 00:00:09]「接下來是代辦事項」（發音比對）", block)
        self.assertIn("「代辦事項」唸起來像知識庫的「待辦事項」（中文唸法相近）", block)
        self.assertIn("待辦事項：會議中指派", block)
        self.assertNotIn("先看看進度", block)
        definition_part = block.split("待辦事項：", 1)[1].splitlines()[0]
        self.assertLessEqual(len(definition_part), ca.HINT_DEFINITION_CHARS + 2)      # 定義被截短，加上「…」

    def test_uncertain_and_low_confidence_lines_are_flagged_without_extra_evidence(self):
        chunk = "\n".join([line("今天就到這裡", "00:00:01", "00:00:04"), line("那個資料科北運的演練", "00:00:05"), line("正常的一句話", "00:00:10")])
        assist = ca.CleaningAssist([], RECORDS, {"[00:00:05 - 00:00:09]": -1.8, "[00:00:10 - 00:00:09]": -0.2})
        block = assist.block_for_chunk(chunk, uncertain_terms=["今天就到這裡"])
        self.assertIn("「今天就到這裡」（語意不明）", block)
        self.assertIn("「那個資料科北運的演練」（辨識信心低）", block)
        self.assertNotIn("正常的一句話", block)
        self.assertNotIn("可能相關的知識", block)                                      # 不另外附（無法可靠判斷的）知識

    def test_hint_matches_the_line_the_ai_sees_after_a_certain_fix(self):
        seen = line("報表用 SQL 從 Orocle 匯出", "00:00:05")
        original = hit("報表用 SEQUEL 從 Orocle 匯出", "Orocle", "Oracle", "00:00:05", kind="en_sound")
        assist = ca.CleaningAssist([{**original, "chunk_line": seen}], RECORDS)
        block = assist.block_for_chunk(seen)
        self.assertIn("「Orocle」唸起來像知識庫的「Oracle」", block)
        self.assertIn("報表用 SQL 從 Orocle 匯出", block)

    def test_limits_and_priority(self):
        lines = [line(f"第{i}句代辦事項", f"00:{i // 60:02d}:{i % 60:02d}") for i in range(30)]
        hits = [hit(f"第{i}句代辦事項", "代辦事項", "待辦事項", start=f"00:{i // 60:02d}:{i % 60:02d}") for i in range(30)]
        assist = ca.CleaningAssist(hits, RECORDS)
        block = assist.block_for_chunk("\n".join(lines))
        self.assertEqual(block.count("唸起來像知識庫的「"), ca.HINT_MAX_ITEMS)
        # 名額有限時，有發音線索的先於「只是辨識信心低」的
        mixed = ca.CleaningAssist(hits[:12], RECORDS, {ca.line_key(l): -2.0 for l in lines})
        block = mixed.block_for_chunk("\n".join(lines))
        self.assertEqual(block.count("唸起來像知識庫的「"), 12)
        self.assertEqual(len(mixed.flagged), ca.HINT_MAX_ITEMS)


class EffectTests(unittest.TestCase):
    RAW = "\n".join([
        line("接下來是代辦事項", "00:00:05"), line("報表用 SEQUEL 撈資料", "00:00:10"),
        line("那個資料科北運的演練", "00:00:15"), line("這裡其實是代辦人員", "00:00:20"),
    ])

    def certain(self, text, span, term, start):
        return {**hit(text, span, term, start, kind="alias"), "tier": "certain"}

    def test_only_certain_changes_that_stayed_in_the_cleaned_transcript_are_recorded(self):
        cleaned = "\n".join([
            line("接下來是待辦事項", "00:00:05"), line("報表用 SQL 撈資料", "00:00:10"),
            line("那個資料科北運的演練", "00:00:15"), line("這裡其實是承辦人員", "00:00:20"),
        ])
        certain = [self.certain("報表用 SEQUEL 撈資料", "SEQUEL", "SQL", "00:00:10")]
        suggested = [hit("接下來是代辦事項", "代辦事項", "待辦事項", "00:00:05"), hit("這裡其實是代辦人員", "代辦人員", "待辦人員", "00:00:20")]
        assist = ca.CleaningAssist(suggested, RECORDS, {"[00:00:15 - 00:00:09]": -2.0}, certain_hits=certain)
        summary = ca.summarize_effect(self.RAW, cleaned, assist)
        self.assertEqual(summary["version"], 3)
        self.assertEqual(summary["counts"], {"changed": 1})                   # 建議的不改、也不列
        self.assertEqual([(item["time"], item["span"], item["term"]) for item in summary["items"]], [("00:00:10", "SEQUEL", "SQL")])
        self.assertEqual(summary["items"][0]["context"], "報表用 SEQUEL 撈資料")        # 顯示原始逐字稿的句子
        self.assertEqual(summary["items"][0]["key"], "[00:00:10 - 00:00:09]")

    def test_a_certain_change_the_ai_rewrote_away_is_not_reported_as_a_change(self):
        certain = [self.certain("報表用 SEQUEL 撈資料", "SEQUEL", "SQL", "00:00:10")]
        assist = ca.CleaningAssist([], RECORDS, certain_hits=certain)
        self.assertEqual(ca.summarize_effect(self.RAW, line("報表用結構化查詢語言撈資料", "00:00:10"), assist)["items"], [])
        self.assertEqual(ca.summarize_effect(self.RAW, line("報表用 SEQUEL 撈資料", "00:00:10"), assist)["items"], [])   # 還是原詞：沒改成
        self.assertEqual(ca.summarize_effect(self.RAW, "", assist)["items"], [])                                       # 找不到那一句

    def test_duplicate_hits_become_one_item(self):
        certain = [self.certain("報表用 SEQUEL 撈資料", "SEQUEL", "SQL", "00:00:10")] * 2
        summary = ca.summarize_effect(self.RAW, line("報表用 SQL 撈資料", "00:00:10"), ca.CleaningAssist([], RECORDS, certain_hits=certain))
        self.assertEqual(len(summary["items"]), 1)

    def test_applied_changes_reads_every_saved_format(self):
        v3 = {"version": 3, "items": [{"time": "00:00:10", "span": "SEQUEL", "term": "SQL", "context": "x"}], "counts": {"changed": 1}}
        self.assertEqual([item["span"] for item in ca.applied_changes(v3)], ["SEQUEL"])
        v2 = {"version": 2, "items": [
            {"span": "SEQUEL", "term": "SQL", "tier": "certain", "applied": True},
            {"span": "SEQUEL", "term": "SQL", "tier": "certain", "applied": False},      # 使用者當時還原的
            {"span": "Orocle", "term": "Oracle", "tier": "suggested", "applied": True},   # 使用者當時套用的建議：不是系統自己改的
        ]}
        self.assertEqual(len(ca.applied_changes(v2)), 1)
        v1 = {"hits": [{"time": "00:00:05", "span": "代辦", "term": "待辦", "kind": "zh_sound", "status": "已修正"},
                       {"time": "00:00:06", "span": "清達", "term": "示範", "status": "未修正"}], "repairs": [{"original": "x"}]}
        self.assertEqual([(item["span"], item["context"]) for item in ca.applied_changes(v1)], [("代辦", "")])
        self.assertEqual(ca.applied_changes(None), [])
        self.assertEqual(ca.applied_changes({}), [])


class ReplaceSpanTests(unittest.TestCase):
    def test_english_spans_match_whole_words_only(self):
        self.assertEqual(ca.replace_span("用 SEQUEL 和 MySEQUEL", "SEQUEL", "SQL"), "用 SQL 和 MySEQUEL")
        self.assertEqual(ca.replace_span("MySQL 和 SQL", "SQL", "SQLite"), "MySQL 和 SQLite")
        self.assertEqual(ca.replace_span("用 S Q L 查", "S Q L", "SQL"), "用 SQL 查")

    def test_chinese_spans_are_plain_replacements(self):
        self.assertEqual(ca.replace_span("代辦事項和代辦事項", "代辦事項", "待辦事項"), "待辦事項和待辦事項")

    def test_no_op_cases(self):
        self.assertEqual(ca.replace_span("沒有", "SQL", "SQL"), "沒有")
        self.assertEqual(ca.replace_span("沒有", "", "x"), "沒有")
        self.assertEqual(ca.replace_span("沒有這個詞", "SQL", "Oracle"), "沒有這個詞")


class GuardTests(unittest.TestCase):
    """建議（不確定）的比對，AI 如果還是把原詞換掉了，要換回原詞。"""

    RAW = "\n".join([line("報表從 Orocle 匯出", "00:00:05"), line("接下來是代辦事項", "00:00:10"), line("這句沒有問題", "00:00:15")])

    def assist(self):
        return ca.CleaningAssist([
            hit("報表從 Orocle 匯出", "Orocle", "Oracle", "00:00:05", kind="en_sound"),
            hit("接下來是代辦事項", "代辦事項", "待辦事項", "00:00:10"),
        ], RECORDS)

    def test_terms_swapped_in_by_the_ai_are_restored(self):
        cleaned = "\n".join([line("報表從 Oracle 匯出", "00:00:05"), line("接下來是待辦事項", "00:00:10"), line("這句沒有問題", "00:00:15")])
        guarded, notes = self.assist().guard_chunk(self.RAW, cleaned, "## 已修正\n- 「Orocle」→「Oracle」")
        self.assertEqual(guarded.splitlines(), self.RAW.splitlines())
        self.assertIn("## 知識庫校正保護", notes)
        self.assertIn("「Oracle」→「Orocle」", notes)
        self.assertIn("「待辦事項」→「代辦事項」", notes)

    def test_other_changes_and_other_lines_are_left_alone(self):
        cleaned = "\n".join([line("報表從 Orocle 匯出。", "00:00:05"), line("接下來是代辦事項", "00:00:10"), line("這句沒有問題", "00:00:15")])
        guarded, notes = self.assist().guard_chunk(self.RAW, cleaned, "原始筆記")
        self.assertEqual(guarded, cleaned)
        self.assertEqual(notes, "原始筆記")

    def test_a_term_that_was_already_in_the_original_line_is_not_touched(self):
        raw = line("Oracle 和 Orocle 都有", "00:00:05")
        assist = ca.CleaningAssist([hit("Oracle 和 Orocle 都有", "Orocle", "Oracle", "00:00:05", kind="en_sound")], RECORDS)
        guarded, _notes = assist.guard_chunk(raw, line("Oracle 和 Oracle 都有", "00:00:05"), "")
        self.assertIn("Oracle 和 Oracle 都有", guarded)         # 原句本來就有這個詞，無法確定哪一個是換進去的

    def test_only_the_chunks_own_lines_are_considered(self):
        assist = ca.CleaningAssist([hit("別段的句子 Orocle", "Orocle", "Oracle", "00:09:00", kind="en_sound")], RECORDS)
        cleaned = line("這段提到 Oracle", "00:00:05")
        self.assertEqual(assist.guard_chunk(line("這段提到 Orocle", "00:00:05"), cleaned, "")[0], cleaned)

    def test_no_hits_means_nothing_to_guard(self):
        self.assertEqual(ca.CleaningAssist([], RECORDS).guard_chunk(self.RAW, self.RAW, "x"), (self.RAW, "x"))


class StorageTests(unittest.TestCase):
    def test_save_and_load_round_trip_and_empty_cases(self):
        with tempfile.TemporaryDirectory() as results_dir:
            self.assertIsNone(ca.load_kb_assist_summary(results_dir))
            self.assertIsNone(ca.load_kb_assist_summary(""))
            ca.save_kb_assist_summary(results_dir, {"hits": [], "repairs": []})
            self.assertIsNone(ca.load_kb_assist_summary(results_dir))                # 沒有任何內容就不顯示區塊
            ca.save_kb_assist_summary(results_dir, {"items": [], "counts": {}})
            self.assertIsNone(ca.load_kb_assist_summary(results_dir))
            ca.save_kb_assist_summary(results_dir, {"version": 3, "items": [{"span": "x", "term": "y"}], "counts": {"changed": 1}})
            self.assertEqual(ca.load_kb_assist_summary(results_dir)["items"][0]["span"], "x")
            summary = {"hits": [{"time": "00:00:05", "span": "代辦", "term": "待辦", "status": "已修正"}], "repairs": []}
            ca.save_kb_assist_summary(results_dir, summary)
            self.assertEqual(ca.load_kb_assist_summary(results_dir)["hits"][0]["span"], "代辦")
            Path(results_dir, ca.SUMMARY_FILENAME).write_text("{broken", encoding="utf-8")
            self.assertIsNone(ca.load_kb_assist_summary(results_dir))


if __name__ == "__main__":
    unittest.main()
