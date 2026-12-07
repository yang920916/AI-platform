import re
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
UI_SOURCE_FILES = (
    PROJECT_ROOT / "app" / "static" / "index.html",
    PROJECT_ROOT / "app" / "static" / "app.js",
    PROJECT_ROOT / "app" / "main.py",
    PROJECT_ROOT / "app" / "priority_scheduler.py",
    PROJECT_ROOT / "app" / "cluster_manager.py",
)

# Covers the emoji blocks and the presentation selectors used by keycap and
# text-symbol emoji. Keeping this check near the UI prevents platform-specific
# color emoji from slipping back into labels, buttons, or status messages.
EMOJI_PATTERN = re.compile(
    "["
    "\u2300-\u23ff"
    "\u2600-\u27bf"
    "\ufe0f"
    "\U0001F1E6-\U0001F1FF"
    "\U0001F300-\U0001FAFF"
    "]"
)


class UiPresentationTests(unittest.TestCase):
    def test_ui_sources_do_not_contain_emoji(self):
        findings = []
        for path in UI_SOURCE_FILES:
            source = path.read_text(encoding="utf-8")
            for line_number, line in enumerate(source.splitlines(), start=1):
                if EMOJI_PATTERN.search(line):
                    findings.append(f"{path.relative_to(PROJECT_ROOT)}:{line_number}: {line.strip()}")

        self.assertEqual([], findings, "UI sources contain emoji:\n" + "\n".join(findings))

    def test_stat_cards_use_inline_vector_icons(self):
        source = (PROJECT_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
        vector_icons = re.findall(
            r'<div class="stat-icon [^"]+" aria-hidden="true">\s*<svg\b',
            source,
        )
        self.assertEqual(8, len(vector_icons))


if __name__ == "__main__":
    unittest.main()
