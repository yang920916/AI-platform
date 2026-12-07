"""描述與留言用的 Markdown 渲染器（static/js/md.js）。

在 Node 裡用最小的假 DOM 跑「真正的」md.js（不是重寫一份邏輯），檢查語法、跳脫與安全。
沒有 node 時略過（開發機有；跟 internal-request-portal 的前端規則測試一樣）。
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SYSTEM_DIR = Path(__file__).resolve().parents[1]
JS_DIR = SYSTEM_DIR / "backend" / "static" / "js"
HARNESS = Path(__file__).resolve().parent / "js"

# 渲染器會產生的標籤；其他任何標籤（script、img、iframe、svg…）都不該出現。
ALLOWED_TAGS = {"div", "p", "br", "strong", "em", "del", "code", "pre", "a", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6",
                "blockquote", "table", "thead", "tbody", "tr", "th", "td", "hr", "span", "input"}

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="沒有 node，略過 Markdown 渲染測試")


@pytest.fixture(scope="module")
def workdir(tmp_path_factory):
    folder = tmp_path_factory.mktemp("md")
    (folder / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for name in ("dom.js", "md.js"):
        shutil.copy(JS_DIR / name, folder / name)
    for name in ("dom_shim.mjs", "run_md.mjs"):
        shutil.copy(HARNESS / name, folder / name)
    return folder


def run(workdir, *sources):
    done = subprocess.run(["node", "run_md.mjs"], cwd=workdir, input=json.dumps(list(sources)), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)
    return payload["results"] if len(sources) > 1 else payload["results"][0], payload["ms"]


def html(workdir, source):
    return run(workdir, source)[0]


def wrap(inner):
    return f'<div class="markdown">{inner}</div>'


# ── 行內格式 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "source,expected",
    [
        ("**粗體** 和 *斜體* 和 ~~刪除~~ 和 `code`", "<p><strong>粗體</strong> 和 <em>斜體</em> 和 <del>刪除</del> 和 <code>code</code></p>"),
        ("**粗體裡有 *斜體* 與 `碼`**", "<p><strong>粗體裡有 <em>斜體</em> 與 <code>碼</code></strong></p>"),
        ("~~**舊的**~~", "<p><del><strong>舊的</strong></del></p>"),
        ("[文字](https://example.com/a?b=1)", '<p><a href="https://example.com/a?b=1" target="_blank" rel="noopener noreferrer">文字</a></p>'),
        ("[**粗**連結](https://example.com)", '<p><a href="https://example.com" target="_blank" rel="noopener noreferrer"><strong>粗</strong>連結</a></p>'),
        ("看 https://example.com/x。", '<p>看 <a href="https://example.com/x" target="_blank" rel="noopener noreferrer">https://example.com/x</a>。</p>'),
        ("[看板](https://todo.example/?board=2)", '<p><a href="https://todo.example/?board=2">看板</a></p>'),
        ("寄給 [我](mailto:a@example.com)", '<p>寄給 <a href="mailto:a@example.com" target="_blank" rel="noopener noreferrer">我</a></p>'),
        (r"\*不是斜體\* 與 \`不是碼\` 與 \[不是連結\]", "<p>*不是斜體* 與 `不是碼` 與 [不是連結]</p>"),
        ("TODO_REQUEST_SYNC_KEY 與 __init__ 與 a * b * c", "<p>TODO_REQUEST_SYNC_KEY 與 __init__ 與 a * b * c</p>"),
        ("第一行\n第二行", "<p>第一行<br>第二行</p>"),
        ("`**不要**變粗體`", "<p><code>**不要**變粗體</code></p>"),
    ],
)
def test_inline_formatting(workdir, source, expected):
    assert html(workdir, source) == wrap(expected)


# ── 區塊 ────────────────────────────────────────────────────────────────

def test_headings_one_to_six_and_hashtags_are_not_headings(workdir):
    source = "\n".join(f"{'#' * n} 標題{n}" for n in range(1, 7)) + "\n#沒有空格不是標題\n####### 七個也不是"
    result = html(workdir, source)
    for level in range(1, 7):
        assert f"<h{level}>標題{level}</h{level}>" in result
    assert "<p>#沒有空格不是標題<br>####### 七個也不是</p>" in result
    assert html(workdir, "## 結尾有井號 ##") == wrap("<h2>結尾有井號</h2>")


def test_nested_bullets_like_the_original_description(workdir):
    source = "- 之後會需要行動版\n  - 客戶之後要怎麼存取\n- 客戶（醫生）\n  - 且報價\n  - 故流程改成\n- 報價單匯出 **一模一樣**"
    assert html(workdir, source) == wrap(
        "<ul><li>之後會需要行動版<ul><li>客戶之後要怎麼存取</li></ul></li><li>客戶（醫生）<ul><li>且報價</li><li>故流程改成</li></ul></li>"
        "<li>報價單匯出 <strong>一模一樣</strong></li></ul>"
    )


def test_three_level_nesting_and_dedent(workdir):
    assert html(workdir, "- a\n  - b\n    - c\n- d") == wrap("<ul><li>a<ul><li>b<ul><li>c</li></ul></li></ul></li><li>d</li></ul>")


def test_ordered_lists_keep_their_start_number_and_can_nest(workdir):
    assert html(workdir, "3. 三\n4. 四\n   - 子項") == wrap('<ol start="3"><li>三</li><li>四<ul><li>子項</li></ul></li></ol>')
    assert html(workdir, "1. 一\n2. 二") == wrap("<ol><li>一</li><li>二</li></ol>")


def test_task_lists_render_read_only_checkboxes(workdir):
    result = html(workdir, "- [ ] 還沒做\n- [x] 做完了\n- [X] 也做完了")
    assert result.count('<li class="task">') == 3
    assert '<input type="checkbox" aria-label="還沒做" disabled>' in result, "未完成：沒有 checked，而且是唯讀"
    assert '<input type="checkbox" aria-label="做完了" checked disabled>' in result
    assert '<input type="checkbox" aria-label="也做完了" checked disabled>' in result
    assert "<span>做完了</span>" in result


def test_blank_line_between_items_keeps_one_list_and_other_bullets_work(workdir):
    assert html(workdir, "- 一\n\n- 二") == wrap("<ul><li>一</li><li>二</li></ul>")
    assert html(workdir, "* 星\n+ 加\n• 點") == wrap("<ul><li>星</li><li>加</li><li>點</li></ul>")


def test_indented_continuation_lines_stay_in_the_same_item(workdir):
    assert html(workdir, "- 第一行\n  第二行\n- 下一個") == wrap("<ul><li>第一行<br>第二行</li><li>下一個</li></ul>")


def test_switching_list_type_starts_a_new_list(workdir):
    assert html(workdir, "- 點\n1. 數") == wrap("<ul><li>點</li></ul><ol><li>數</li></ol>")


def test_blockquotes_can_hold_formatting_lists_and_nested_quotes(workdir):
    assert html(workdir, "> **提醒**\n> 下一行") == wrap("<blockquote><p><strong>提醒</strong><br>下一行</p></blockquote>")
    assert html(workdir, "> - 一\n> - 二") == wrap("<blockquote><ul><li>一</li><li>二</li></ul></blockquote>")
    assert html(workdir, "> 外層\n> > 內層") == wrap("<blockquote><p>外層</p><blockquote><p>內層</p></blockquote></blockquote>")


def test_code_blocks_keep_their_content_literally(workdir):
    result = html(workdir, "```js\nconst a = '<b>x</b>';\n- 不是清單\n```\n後面")
    assert result == wrap("<pre data-lang=\"js\"><code>const a = '&lt;b&gt;x&lt;/b&gt;';\n- 不是清單</code></pre><p>後面</p>")
    assert html(workdir, "~~~\n波浪線也可以\n~~~") == wrap("<pre><code>波浪線也可以</code></pre>")
    assert html(workdir, "```\n沒有結尾也不會出錯") == wrap("<pre><code>沒有結尾也不會出錯</code></pre>")


@pytest.mark.parametrize("rule", ["---", "***", "___", "- - -", "  ----------"])
def test_horizontal_rules(workdir, rule):
    assert html(workdir, f"上\n{rule}\n下") == wrap("<p>上</p><hr><p>下</p>")


# ── 表格 ────────────────────────────────────────────────────────────────

def test_tables_with_alignment_inline_formatting_and_padding(workdir):
    source = "| 項目 | 數量 | 備註 |\n|:-----|-----:|:----:|\n| **蘋果** | 3 | `ok` |\n| 香蕉 | 12 |"
    assert html(workdir, source) == wrap(
        '<div class="md-table"><table><thead><tr><th style="text-align: left">項目</th><th style="text-align: right">數量</th><th style="text-align: center">備註</th></tr></thead>'
        '<tbody><tr><td style="text-align: left"><strong>蘋果</strong></td><td style="text-align: right">3</td><td style="text-align: center"><code>ok</code></td></tr>'
        '<tr><td style="text-align: left">香蕉</td><td style="text-align: right">12</td><td style="text-align: center"></td></tr></tbody></table></div>'
    )


def test_tables_without_outer_pipes_and_with_escaped_pipes(workdir):
    result = html(workdir, "甲 | 乙\n--- | ---\na \\| b | c")
    assert "<th>甲</th><th>乙</th>" in result and "<td>a | b</td><td>c</td>" in result


def test_a_line_with_pipes_is_only_a_table_with_a_matching_delimiter_row(workdir):
    assert html(workdir, "a | b | c") == wrap("<p>a | b | c</p>")
    assert html(workdir, "a | b\n--- | --- | ---") != html(workdir, "a | b\n--- | ---"), "欄數對不起來就不是表格"
    assert "<table>" not in html(workdir, "a | b\n--- | --- | ---")


def test_table_ends_at_a_blank_line(workdir):
    assert html(workdir, "| a |\n|---|\n| 1 |\n\n之後").endswith("</table></div><p>之後</p></div>")


# ── 安全：使用者輸入絕不會變成 HTML 或腳本 ───────────────────────────────────

@pytest.mark.parametrize(
    "source",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "<a href=\"javascript:alert(1)\">x</a>",
        "**<b onmouseover=alert(1)>粗</b>**",
        "[x](javascript:alert(1))",
        "[x](data:text/html,<script>alert(1)</script>)",
        "[x](vbscript:msgbox(1))",
        "[x](  javascript:alert(1))",
        "| <script> |\n|---|\n| <img src=x onerror=alert(1)> |",
        "> <iframe src=//evil.example></iframe>",
        "- <svg onload=alert(1)>",
        "```\n<script>alert(1)</script>\n```",
    ],
)
def test_raw_html_and_dangerous_links_never_become_markup(workdir, source):
    result = html(workdir, source)
    # 輸出裡的文字一律已經跳脫（< 變成 &lt;），所以任何真正的「<」都是渲染器自己產生的標籤：
    tags = re.findall(r"<(/?)([a-z0-9]+)([^>]*)>", result)
    assert tags, result
    for _closing, name, attributes in tags:
        assert name in ALLOWED_TAGS, (source, name, result)
        assert not re.search(r"\bon\w+\s*=", attributes), (source, attributes)
        if name == "a":
            href = re.search(r'href="([^"]*)"', attributes)
            assert href and re.match(r"^(https?://|mailto:)", href.group(1)), (source, attributes)
    assert result.count("<") == len(tags), "沒有任何一個「<」是使用者輸入的"


def test_images_are_never_loaded_they_become_links(workdir):
    result = html(workdir, "![封面](https://evil.example/track.png)")
    assert "<img" not in result
    assert result == wrap('<p><a href="https://evil.example/track.png" target="_blank" rel="noopener noreferrer">圖片：封面</a></p>')


def test_quotes_in_urls_cannot_break_out_of_the_attribute(workdir):
    result = html(workdir, '[x](https://example.com/"onmouseover="alert(1))')
    assert 'onmouseover="alert' not in result and "&quot;onmouseover=&quot;" in result


def test_links_open_safely_in_a_new_tab(workdir):
    result = html(workdir, "https://example.com [a](https://example.org)")
    assert result.count('rel="noopener noreferrer"') == 2 and result.count('target="_blank"') == 2


# ── 極端輸入不會當掉、不會花太久 ─────────────────────────────────────────

def test_deeply_nested_input_does_not_blow_up(workdir):
    results, _ = run(workdir, "> " * 300 + "深", "- " + "**" * 5000, "*a* " * 3000, "- a\n" + "  " * 200 + "- b")
    assert all(item.startswith('<div class="markdown">') for item in results)


def test_pathological_lines_finish_quickly(workdir):
    _, elapsed = run(workdir, "**" * 10000, "[" * 10000, "`" * 10000, ("*a " * 5000), "~~" * 10000, "| " * 5000 + "\n" + "|-" * 5000, "- " * 5000)
    assert elapsed < 3000, f"花了 {elapsed} ms"


def test_empty_and_odd_inputs(workdir):
    assert html(workdir, "") == wrap("")
    assert html(workdir, "\r\n\r\n") == wrap("")
    assert html(workdir, "a\r\nb") == wrap("<p>a<br>b</p>")
    assert html(workdir, "   ") == wrap("")


# ── @提及 ───────────────────────────────────────────────────────────────

def test_mentions_render_as_a_name_chip_and_keep_the_account_in_a_data_attribute(workdir):
    assert html(workdir, "請 @[王小美](u:staff) 看一下") == wrap('<p>請 <span class="mention" data-user="staff">@王小美</span> 看一下</p>')
    assert html(workdir, "**@[Dave](u:e0001.x-y_z@corp)**") == wrap('<p><strong><span class="mention" data-user="e0001.x-y_z@corp">@Dave</span></strong></p>')
    two = html(workdir, "@[甲](u:a) 和 @[乙](u:b)")
    assert two.count('class="mention"') == 2


@pytest.mark.parametrize(
    "source",
    [
        "@staff 你好",                      # 沒有用選單插入的 @ 不算提及
        "@[壞掉](u:)",                      # 沒有帳號
        "@[x](u:a b)",                      # 帳號含空白
        "@[](u:staff)",                     # 沒有名稱
        "@[x](javascript:alert(1))",        # 不是 u: 格式
        "@[x](u:<script>)",                 # 帳號含不允許的字元
    ],
)
def test_things_that_only_look_like_mentions_stay_plain_text(workdir, source):
    assert "mention" not in html(workdir, source)


def test_a_mention_name_can_never_inject_markup(workdir):
    out = html(workdir, "@[<img src=x onerror=alert(1)>](u:staff)")
    assert "<img" not in out and "&lt;img" in out and out.count('class="mention"') == 1
