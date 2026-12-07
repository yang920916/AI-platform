import importlib.util
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "app" / "traditional_chinese.py"
SPEC = importlib.util.spec_from_file_location("traditional_chinese", MODULE_PATH)
traditional_chinese = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(traditional_chinese)

convert = traditional_chinese.convert_to_traditional_chinese


class TraditionalChineseNormalizationTests(unittest.TestCase):
    def test_permission_term_is_not_rewritten(self):
        self.assertEqual(convert("權限矩陣"), "權限矩陣")
        self.assertEqual(convert("权限矩阵"), "權限矩陣")
        self.assertEqual(convert("資料庫權限要重新設定"), "資料庫權限要重新設定")

    def test_protected_terms_keep_taiwan_form_from_traditional_and_simplified(self):
        cases = {
            "演算法": "演算法",
            "推荐演算法": "推薦演算法",
            "系統參數": "系統參數",
            "系统参数": "系統參數",
            "舉個實例": "舉個實例",
            "举个实例": "舉個實例",
            "待辦項目": "待辦項目",
            "待办项目": "待辦項目",
            "事項目前還沒完成": "事項目前還沒完成",
            "聯絡窗口": "聯絡窗口",
            "联络窗口": "聯絡窗口",
            "儀表板": "儀表板",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(convert(source), expected)

    def test_wanted_s2twp_conversions_still_apply(self):
        self.assertEqual(
            convert("请给软件管理员开数据库权限，内存不够要改程序"),
            "請給軟體管理員開資料庫權限，記憶體不夠要改程式",
        )

    def test_common_taiwan_terms_are_left_alone(self):
        text = "帳號 資料庫 伺服器 介面 預設 使用者 設定 專案"
        self.assertEqual(convert(text), text)

    def test_empty_text(self):
        self.assertEqual(convert(""), "")


if __name__ == "__main__":
    unittest.main()
