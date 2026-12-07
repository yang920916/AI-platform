import importlib.util
import sys
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[2] / "meeting-system" / "app"


def load(name):
    spec = importlib.util.spec_from_file_location(name, APP_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


ca = load("cleaning_assist")
sys.modules["cleaning_assist"] = ca        # kb_corrections 單獨載入時用得到
kc = load("kb_corrections")


def line(text, start="00:00:05", end="00:00:09"):
    return f"[{start} - {end}] {text}"


def hit(text, span, term, start="00:00:05", kind="alias", record_id="r1"):
    return {"line": line(text, start), "time": start, "span": span, "term": term, "category": "glossary",
            "record_id": record_id, "kind": kind, "score": 1.0}


RECORDS = [
    {"id": "r1", "term": "SQL", "aliases": ["SEQUEL"]},
    {"id": "r2", "term": "Oracle"},
    {"id": "r3", "term": "待辦事項"},
]


class ClassifyTests(unittest.TestCase):
    def tier(self, hits, records=RECORDS):
        return [h["tier"] for h in kc.classify_hits(hits, records)]

    def test_only_registered_aliases_are_certain(self):
        hits = [
            hit("報表用 SEQUEL 撈資料", "SEQUEL", "SQL", kind="alias"),
            hit("從 Orocle 匯出", "Orocle", "Oracle", kind="en_sound"),
            hit("接下來是代辦事項", "代辦事項", "待辦事項", kind="zh_sound"),
        ]
        self.assertEqual(self.tier(hits), ["certain", "suggested", "suggested"])

    def test_an_alias_that_is_another_terms_name_is_not_certain(self):
        hits = [hit("我們用 Oracle 啊", "Oracle", "SQL", kind="alias")]
        self.assertEqual(self.tier(hits), ["suggested"])

    def test_one_character_aliases_are_never_certain(self):
        self.assertEqual(self.tier([hit("他說的", "他", "她", kind="alias")], RECORDS), ["suggested"])

    def test_a_span_that_matches_two_terms_cannot_be_certain(self):
        hits = [hit("用 Sequel 啊", "Sequel", "SQL", kind="alias"), hit("用 Sequel 啊", "Sequel", "SQLite", kind="alias")]
        self.assertEqual(self.tier(hits), ["suggested", "suggested"])

    def test_same_span_on_different_lines_is_judged_per_line(self):
        hits = [hit("用 Sequel 啊", "Sequel", "SQL", start="00:00:05"), hit("Sequel 很好", "Sequel", "SQL", start="00:00:20")]
        self.assertEqual(self.tier(hits), ["certain", "certain"])

    def test_input_is_not_mutated(self):
        hits = [hit("報表用 SEQUEL", "SEQUEL", "SQL")]
        kc.classify_hits(hits, RECORDS)
        self.assertNotIn("tier", hits[0])


class ApplyCertainTests(unittest.TestCase):
    RAW = "\n".join([line("報表用 SEQUEL 和 MySEQUEL 撈資料", "00:00:05"), line("接下來是代辦事項", "00:00:10"), "沒有時間戳的行"])

    def test_certain_hits_are_replaced_on_their_own_line_only(self):
        hits = kc.classify_hits([
            hit("報表用 SEQUEL 和 MySEQUEL 撈資料", "SEQUEL", "SQL", "00:00:05"),
            hit("接下來是代辦事項", "代辦事項", "待辦事項", "00:00:10", kind="zh_sound"),
        ], RECORDS)
        result = kc.apply_certain_to_transcript(self.RAW, hits)
        self.assertEqual(result.splitlines(), [
            line("報表用 SQL 和 MySEQUEL 撈資料", "00:00:05"),      # 整詞才換
            line("接下來是代辦事項", "00:00:10"),                      # 建議的不動
            "沒有時間戳的行",
        ])

    def test_nothing_certain_returns_the_transcript_unchanged(self):
        hits = kc.classify_hits([hit("接下來是代辦事項", "代辦事項", "待辦事項", "00:00:10", kind="zh_sound")], RECORDS)
        self.assertEqual(kc.apply_certain_to_transcript(self.RAW, hits), self.RAW)
        self.assertEqual(kc.apply_certain_to_transcript(self.RAW, []), self.RAW)


class ChunkLineTests(unittest.TestCase):
    def test_suggestions_on_a_line_with_a_certain_fix_remember_the_line_the_ai_will_see(self):
        raw = "\n".join([line("報表用 SEQUEL 從 Orocle 匯出", "00:00:05"), line("接下來是代辦事項", "00:00:10")])
        hits = kc.classify_hits([
            hit("報表用 SEQUEL 從 Orocle 匯出", "SEQUEL", "SQL", "00:00:05"),
            hit("報表用 SEQUEL 從 Orocle 匯出", "Orocle", "Oracle", "00:00:05", kind="en_sound"),
            hit("接下來是代辦事項", "代辦事項", "待辦事項", "00:00:10", kind="zh_sound"),
        ], RECORDS)
        replaced = kc.apply_certain_to_transcript(raw, hits)
        suggested = kc.attach_chunk_lines([h for h in hits if h["tier"] != "certain"], raw, replaced)
        self.assertEqual(suggested[0]["chunk_line"], line("報表用 SQL 從 Orocle 匯出", "00:00:05"))
        self.assertEqual(suggested[0]["line"], line("報表用 SEQUEL 從 Orocle 匯出", "00:00:05"))     # 結果頁顯示的仍是原始句子
        self.assertNotIn("chunk_line", suggested[1])                                                      # 沒被換過的句子不需要

    def test_mismatched_line_counts_leave_hits_alone(self):
        hits = [hit("a", "x", "y")]
        self.assertEqual(kc.attach_chunk_lines(hits, "a\nb", "a"), hits)


if __name__ == "__main__":
    unittest.main()
