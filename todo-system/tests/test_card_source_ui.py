"""卡片上的「需求資訊」（從需求提報系統自動帶過來）的排版。

使用者回報：標籤和內容全部錯開（「提出人」的內容跑到下一欄、「使用部門」的標籤跑到最右邊…）。原因是格狀排版裡 dt、dd 各自佔一格，
所以標籤與內容被分到不同欄、不同列。現在每一項「標籤＋內容」包成一組、一格（標籤在上、內容在下），沒有內容的項目整個不放。
跑的是真正的 card-source.js（Node 裡只有 DOM 是最小的替身）。
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
JS_DIR = SYSTEM_DIR / "backend" / "static" / "js"
CSS = SYSTEM_DIR / "backend" / "static" / "css" / "card.css"
HARNESS = Path(__file__).resolve().parent / "js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過需求資訊排版測試")


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("card_source_ui")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for source in JS_DIR.glob("*.js"):
        shutil.copy(source, tmp_path / source.name)
    for name in ("report_dom_shim.mjs", "run_card_source.mjs"):
        shutil.copy(HARNESS / name, tmp_path / name)
    done = subprocess.run(["node", "run_card_source.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_every_label_and_its_value_sit_together_in_one_cell(result):
    full = result["full"]
    assert full["listTag"] == "dl" and full["strayDtDd"] == 0, "dt／dd 不能直接放在格狀排版裡：各自佔一格就會全部錯開"
    assert full["directChildren"] == ["div.kv-item"] * 7, "每一項一組"
    assert full["items"] == [
        ["提出人", "林雅婷", 1, 1], ["使用部門", "產品部", 1, 1], ["緊急程度", "中", 1, 1], ["提報類型", "有專案草稿", 1, 1],
        ["需求處理狀態", "已列入排程", 1, 1], ["提出時間", "2026年10月14日 下午2:16", 1, 1], ["列入排程時間", "2026年11月5日 上午9:27", 1, 1],
    ], "每一組恰好一個標籤、一個內容，順序照原本的；內容是空的（負責單位）的項目整個不放"


@needs_node
def test_the_short_version_for_people_who_cannot_see_the_details_is_grouped_too(result):
    assert result["trimmed"] == [["kv-item", "需求編號", "REQ-2026-0014"], ["kv-item", "處理狀態", "已列入排程"]], "沒有內容的緊急程度不放"
    assert result["noSource"] is None, "不是從需求提報系統來的卡片沒有這一塊"


def test_the_grid_gives_each_group_one_cell_and_the_styles_are_still_there():
    css = CSS.read_text(encoding="utf-8")
    assert ".kv { display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));" in css
    assert ".kv-item { min-width: 0; }" in css and ".kv dt {" in css and ".kv dd {" in css
