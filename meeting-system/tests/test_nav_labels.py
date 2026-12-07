import importlib.util
import re
import sys
import unittest
from pathlib import Path


MEETING_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MEETING_DIR))
SPEC = importlib.util.spec_from_file_location("web_layout", MEETING_DIR / "web_layout.py")
layout = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(layout)

FOOTER_LABELS = ["返回主頁", "登出並切換帳號"]


class NavigationLabelTests(unittest.TestCase):
    """左側圖標旁一定要有文字：員工認不出只有圖示的項目。"""

    def labels_in(self, html_text):
        return re.findall(r'<a class="nav-link[^"]*" href="[^"]*">.*?<span>(.*?)</span></a>', html_text, flags=re.S)

    def test_every_item_a_role_can_see_has_a_text_label_next_to_its_icon(self):
        for role in ("user", "admin"):
            rendered = layout.nav_sidebar("results", role)
            expected = [item["label"] for item in layout.NAV_ITEMS if role in item["roles"]] + FOOTER_LABELS
            if role == "admin":
                expected.append("系統設定")
            labels = [label.strip() for label in self.labels_in(rendered)]
            self.assertEqual(sorted(labels), sorted(expected), role)
            # 每個連結都有圖示與文字，沒有只剩圖示的項目
            self.assertEqual(rendered.count('class="ui-icon'), len(expected) + 1, role)     # +1：左上角的麥克風

    def test_the_brand_name_is_in_the_rail(self):
        self.assertIn("AI 會議整理", layout.nav_sidebar("upload", "user"))

    def test_the_glass_rail_never_hides_the_labels_on_desktop(self):
        css = layout.GLASS_THEME_CSS
        rules = re.findall(r"body\.glass \.nav-link span\{([^}]*)\}", css)
        self.assertTrue(rules)
        for body in rules:
            for hiding in ("display:none", "opacity:0", "position:absolute", "visibility:hidden"):
                self.assertNotIn(hiding, body.replace(" ", ""))
        # 品牌名稱在桌面版也顯示（只有窄螢幕的頂端一排才收起來）
        self.assertIn("body.glass .sidebar-brand-copy{display:block", css)


if __name__ == "__main__":
    unittest.main()
