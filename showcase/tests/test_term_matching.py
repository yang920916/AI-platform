import importlib.util
import random
import time
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[2] / "meeting-system" / "app" / "term_matching.py"
SPEC = importlib.util.spec_from_file_location("term_matching", MODULE_PATH)
tm = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(tm)

needs_pinyin = unittest.skipUnless(tm.phonetic_available(), "需要 pypinyin（中文發音比對）")


def record(term, category="glossary", aliases=None, status="active", definition="說明", record_id=None):
    return {
        "id": record_id or f"{category}-{term}", "term": term, "category": category, "definition": definition,
        "status": status, "aliases": aliases or [],
    }


def line(text, start="00:00:05"):
    return f"[{start} - 00:00:09] {text}"


def spans(hits):
    return {(hit["span"], hit["term"]) for hit in hits}


class AliasTests(unittest.TestCase):
    def test_normalize_aliases(self):
        self.assertEqual(tm.normalize_aliases("SEQUEL、Sequel，西闊;西闊\n  S-Q-L ", "SQL"), ["SEQUEL", "西闊", "S-Q-L"])   # 去重不分大小寫
        self.assertEqual(tm.normalize_aliases(["sql", "SQL ", "x" * 41, "", "好"], "SQL"), ["好"])
        self.assertEqual(tm.normalize_aliases(None), [])
        self.assertEqual(len(tm.normalize_aliases([f"詞{i}" for i in range(50)])), tm.MAX_ALIASES)

    def test_alias_hits_are_literal_and_word_bounded(self):
        index = tm.TermIndex([record("SQL", aliases=["SEQUEL", "西闊"])])
        hits = tm.find_suspected_mishearings(line("我們用 sequel 查資料，不是 sequels 這個字，西闊語法很簡單"), index)
        self.assertEqual(spans(hits), {("sequel", "SQL"), ("西闊", "SQL")})
        self.assertTrue(all(hit["kind"] == "alias" and hit["score"] == 1.0 for hit in hits))


class EnglishMatchingTests(unittest.TestCase):
    def setUp(self):
        self.index = tm.TermIndex([record("SQL"), record("Oracle"), record("MySQL"), record("Kubernetes"), record("Teams")])

    def find(self, text):
        return spans(tm.find_suspected_mishearings(line(text), self.index))

    def test_sound_alike_spellings(self):
        self.assertEqual(self.find("報表用 SEQUEL 撈資料，從 Orocle 匯出"), {("SEQUEL", "SQL"), ("Orocle", "Oracle")})
        self.assertIn(("Kubernetis", "Kubernetes"), self.find("叢集是 Kubernetis"))
        self.assertIn(("Oracal", "Oracle"), self.find("資料庫是 Oracal"))

    def test_adjacent_words_are_joined(self):
        self.assertIn(("My SEQUEL", "MySQL"), self.find("資料庫是 My SEQUEL"))

    def test_correct_spellings_plurals_and_spelled_out_letters_are_not_flagged(self):
        self.assertEqual(self.find("SQL 跟 Oracle 都是對的，S Q L 也是，oracles 是複數，Teams 開會"), set())

    def test_short_or_far_words_are_ignored(self):
        self.assertEqual(self.find("this is not related at all, oral exam"), set())

    def test_mixed_chinese_english_terms_are_not_phonetically_matched(self):
        index = tm.TermIndex([record("API 串接")])
        self.assertEqual(spans(tm.find_suspected_mishearings(line("權結的部分，API 串接"), index)), set())

    def test_multi_word_english_terms(self):
        index = tm.TermIndex([record("Power BI"), record("SharePoint")])
        found = spans(tm.find_suspected_mishearings(line("報表用 Power Bee 做，文件放在 Share Point"), index))
        self.assertEqual(found, {("Power Bee", "Power BI")})   # 「Share Point」只是空白不同，不算誤聽


@needs_pinyin
class ChineseMatchingTests(unittest.TestCase):
    def setUp(self):
        self.index = tm.TermIndex([
            record("程式碼"), record("著作權"), record("權限矩陣", "projects"), record("待辦事項"),
            record("稽核日誌"), record("簽核流程"), record("吳思妤", "people"), record("青松", "organizations"),
        ])

    def find(self, text):
        return spans(tm.find_suspected_mishearings(line(text), self.index))

    def test_homophones_are_found(self):
        found = self.find("寫程式要注意城市馬、註作權，全縣局鎮跟在辦事項，機和日誌與籤合流程，無私魚同仁負責")
        self.assertEqual(found, {
            ("城市馬", "程式碼"), ("註作權", "著作權"), ("全縣局鎮", "權限矩陣"), ("在辦事項", "待辦事項"),
            ("機和日誌", "稽核日誌"), ("籤合流程", "簽核流程"), ("無私魚", "吳思妤"),
        })

    def test_correct_terms_are_not_flagged(self):
        self.assertEqual(self.find("程式碼的著作權、權限矩陣與待辦事項都沒問題，吳思妤負責稽核日誌和簽核流程"), set())

    def test_two_character_terms_need_identical_sound(self):
        self.assertEqual(self.find("性雜的案子"), set())                       # 唸起來不同
        self.assertIn(("清松", "青松"), self.find("清松的案子"))                # 同音（q-ing s-ong 完全一樣）
        index = tm.TermIndex([record("待辦")])
        self.assertIn(("代辦", "待辦"), spans(tm.find_suspected_mishearings(line("先代辦一下"), index)))

    def test_far_sounding_garbage_is_not_matched(self):
        self.assertEqual(self.find("休白批會負責整理各部門的意見"), set())

    def test_known_forms_and_aliases_are_never_reported_as_mishearings(self):
        index = tm.TermIndex([record("待辦事項"), record("代辦事項", aliases=["在辦事項"])])
        hits = tm.find_suspected_mishearings(line("代辦事項和在辦事項"), index)
        self.assertEqual({(hit["span"], hit["kind"]) for hit in hits}, {("在辦事項", "alias")})

    def test_mixed_terms_are_skipped_for_chinese_matching(self):
        index = tm.TermIndex([record("API 串接")])
        self.assertEqual(spans(tm.find_suspected_mishearings(line("權結的部分"), index)), set())

    def test_threshold_controls_how_strict_longer_terms_are(self):
        strict = tm.find_suspected_mishearings(line("全縣執政的初稿"), self.index, threshold=0.85)
        loose = tm.find_suspected_mishearings(line("全縣執政的初稿"), self.index, threshold=0.7)
        self.assertEqual(spans(strict), set())
        self.assertIn(("全縣執政", "權限矩陣"), spans(loose))

    def test_metadata_ordering_and_determinism(self):
        text = "\n".join([line("先看城市馬", "00:00:05"), "", line("沒有問題", "00:00:10"), line("再看註作權", "00:00:20")])
        first = tm.find_suspected_mishearings(text, self.index)
        again = tm.find_suspected_mishearings(text, self.index)
        self.assertEqual(first, again)
        self.assertEqual([(h["time"], h["span"], h["term"], h["category"], h["kind"]) for h in first],
                         [("00:00:05", "城市馬", "程式碼", "glossary", "zh_sound"), ("00:00:20", "註作權", "著作權", "glossary", "zh_sound")])
        self.assertTrue(first[0]["line"].startswith("[00:00:05"))

    def test_equally_good_terms_are_both_listed(self):
        index = tm.TermIndex([record("議依"), record("有也")])
        hits = tm.find_suspected_mishearings(line("尾議的事"), index)
        self.assertEqual({hit["term"] for hit in hits}, {"議依", "有也"})

    def test_large_knowledge_base_stays_fast(self):
        random.seed(3)
        chars = [chr(code) for code in range(0x4E00, 0x4E00 + 1500)]
        terms = ["".join(random.choice(chars) for _ in range(random.choice([3, 4, 4, 5]))) for _ in range(300)]
        index = tm.TermIndex([record(term) for term in terms])
        transcript = "\n".join(line("".join(random.choice(chars) for _ in range(60)), f"00:{i // 60:02d}:{i % 60:02d}") for i in range(250))
        started = time.perf_counter()
        tm.find_suspected_mishearings(transcript, index)
        self.assertLess(time.perf_counter() - started, 5.0)


class IndexFilteringTests(unittest.TestCase):
    def test_only_active_records_of_matching_categories_are_used(self):
        index = tm.TermIndex([
            record("SQL"), record("Oracle", status="noise"), record("Python", category="rules"), record("Docker", status="inactive"),
        ])
        self.assertEqual([entry["term"] for entry in index.entries], ["SQL"])
        self.assertFalse(tm.TermIndex([record("SQL", status="noise")]))
        self.assertEqual(tm.find_suspected_mishearings(line("SEQUEL"), tm.TermIndex([])), [])

    def test_disabled_by_environment_switch(self):
        index = tm.TermIndex([record("SQL")])
        original = tm.MISHEARING_MATCH_ENABLED
        try:
            tm.MISHEARING_MATCH_ENABLED = False
            self.assertEqual(tm.find_suspected_mishearings(line("SEQUEL"), index), [])
        finally:
            tm.MISHEARING_MATCH_ENABLED = original

    def test_missing_pinyin_package_only_disables_chinese_matching(self):
        saved = tm._pinyin
        try:
            tm._pinyin = None
            index = tm.TermIndex([record("SQL"), record("程式碼", aliases=["城市碼"])])
            hits = tm.find_suspected_mishearings(line("SEQUEL 還有城市馬、城市碼"), index)
            self.assertEqual(spans(hits), {("SEQUEL", "SQL"), ("城市碼", "程式碼")})
        finally:
            tm._pinyin = saved


if __name__ == "__main__":
    unittest.main()
