"""模型回的是 Markdown（還有 LaTeX 數學式）。剖析器與數學式整理是純函式，這裡用 Node 真的執行。

第一個案例直接用使用者實際看到的回答（粗體、標題、清單、數字清單、$…$ 與 $$…$$）；其餘案例是常見的寫法與容易出事的地方：
串流中途的半截標記、金額的 $ 不能當成數學式、snake_case 不能變斜體、連結與圖片不能變成可以點的東西、HTML 要當文字。"""

import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path

import pytest

WIDGET = Path(__file__).resolve().parents[1] / "backend" / "static" / "widget"

NODE_CHECKS = textwrap.dedent(
    r"""
    import assert from "node:assert/strict";
    import { parseMarkdown, parseInline } from "./markdown.mjs";
    import { prettyMath } from "./math.mjs";

    const kinds = (blocks) => blocks.map((b) => b.type);
    // 把一串行內節點攤平成純文字（用來檢查沒有殘留的 ** 或 $ 之類的符號）
    const plain = (nodes) => nodes.map((n) => n.t === "text" ? n.v : n.c ? plain(n.c) : n.v ?? "").join("");
    const allInline = (blocks) => blocks.flatMap((b) => {
      if (b.inline) return [b.inline];
      if (b.type === "list") return b.items.flatMap((i) => [i.inline, ...allInline(i.children)]);
      if (b.type === "quote") return allInline(b.blocks);
      if (b.type === "table") return [...b.head, ...b.rows.flat()];
      return [];
    });
    const types = (nodes) => nodes.map((n) => n.t);

    // ========== 使用者實際看到的那則回答 ==========
    const answer = [
      "當然可以！", "",
      "**一元二次方程式**是指只含有**一個未知數**（通常用 $x$ 表示），且未知數的**最高次數為 2** 的方程式。它的標準形式為：", "",
      "$$", "ax^2 + bx + c = 0", "$$", "",
      "其中：",
      "- $a$、$b$、$c$ 是常數，且 $a \\neq 0$（否則就不是二次方程式了）。",
      "- $x$ 是未知數。", "",
      "### 例如：", "$$", "2x^2 + 5x - 3 = 0", "$$", "這就是一個一元二次方程式。", "",
      "### 解法：", "一元二次方程式可以用以下方法來解：",
      "1. **因式分解**（如果方程式可以分解成兩個一次式的乘積）。",
      "2. **配方法**（將方程式轉化為完全平方的形式）。",
      "3. **求根公式**（也稱為「二次公式」）：",
    ].join("\n");
    const doc = parseMarkdown(answer);
    assert.deepEqual(kinds(doc), ["paragraph", "paragraph", "math", "paragraph", "list", "heading", "math", "paragraph", "heading", "paragraph", "list"]);
    assert.equal(doc[1].inline.filter((n) => n.t === "strong").map((n) => plain(n.c)).join("|"), "一元二次方程式|一個未知數|最高次數為 2");
    assert.deepEqual(doc[1].inline.filter((n) => n.t === "math").map((n) => n.v), ["x"]);
    assert.equal(doc[2].text, "ax^2 + bx + c = 0");
    assert.deepEqual([doc[4].ordered, doc[4].items.length], [false, 2]);
    assert.deepEqual(doc[4].items[0].inline.filter((n) => n.t === "math").map((n) => n.v), ["a", "b", "c", "a \\neq 0"]);
    assert.deepEqual([doc[5].level, plain(doc[5].inline)], [3, "例如："]);
    assert.equal(doc[6].text, "2x^2 + 5x - 3 = 0", "標題後面緊接的 $$ 要成為數學式區塊");
    assert.deepEqual([doc[10].ordered, doc[10].start, doc[10].items.length], [true, 1, 3]);
    assert.ok(doc[10].items.every((item) => item.inline[0].t === "strong"));
    for (const inline of allInline(doc)) {
      const text = plain(inline);
      assert.ok(!/\*\*|\$/.test(text) || inline.some((n) => n.t === "math"), `殘留標記符號：${text}`);
    }
    assert.ok(allInline(doc).every((inline) => !inline.some((n) => n.t === "text" && /\*\*/.test(n.v))), "不能殘留 **");

    // ========== 程式碼 ==========
    assert.deepEqual(parseMarkdown("```js\nlet a = 1;\n```\n後面"), [{ type: "code", lang: "js", text: "let a = 1;" }, parseMarkdown("後面")[0]]);
    assert.deepEqual(parseMarkdown("```\n串流中還沒收到結尾")[0], { type: "code", lang: "", text: "串流中還沒收到結尾" });
    assert.deepEqual(parseInline("用 `npm test` 跑").map((n) => n.t), ["text", "code", "text"]);

    // ========== 表格（含緊接在文字後面、沒有空白行的寫法） ==========
    const table = parseMarkdown("| 項目 | 金額 |\n|---|--:|\n| 差旅 | 1,000 |\n| 住宿 | 2,500 |")[0];
    assert.equal(table.type, "table");
    assert.deepEqual([table.head.length, table.rows.length, table.align], [2, 2, ["", "right"]]);
    assert.equal(plain(table.rows[1][1]), "2,500");
    assert.deepEqual(kinds(parseMarkdown("如下表：\n| a | b |\n|---|---|\n| 1 | 2 |")), ["paragraph", "table"]);
    assert.equal(parseMarkdown("| a | b |\n| 1 | 2 |")[0].type, "paragraph", "沒有分隔列就不是表格");

    // ========== 清單 ==========
    const nested = parseMarkdown("- 水果\n  - 蘋果\n  - 香蕉\n- 蔬菜")[0];
    assert.deepEqual([nested.items.length, nested.items[0].children[0].items.length, plain(nested.items[1].inline)], [2, 2, "蔬菜"]);
    assert.deepEqual(kinds(parseMarkdown("步驟如下：\n1. 先做這個\n2. 再做那個")), ["paragraph", "list"]);
    assert.equal(parseMarkdown("- 一\n\n- 二")[0].items.length, 2, "中間空一行還是同一個清單");
    assert.equal(parseMarkdown("3. 從三開始\n4. 下一個")[0].start, 3);
    assert.deepEqual(kinds(parseMarkdown("- 一\n- 二\n\n後面的段落")), ["list", "paragraph"]);

    // ========== 引用、分隔線、標題 ==========
    const quote = parseMarkdown("> 引用第一行\n> 第二行")[0];
    assert.deepEqual([quote.type, quote.blocks[0].type, types(quote.blocks[0].inline)], ["quote", "paragraph", ["text", "br", "text"]]);
    assert.deepEqual(kinds(parseMarkdown("上面\n\n---\n\n下面")), ["paragraph", "hr", "paragraph"]);
    assert.deepEqual(parseMarkdown("# 一\n## 二\n###### 六").map((b) => b.level), [1, 2, 6]);
    assert.equal(parseMarkdown("#沒有空白不是標題")[0].type, "paragraph");

    // ========== 行內：強調、跳脫、不該誤判的情況 ==========
    assert.deepEqual(types(parseInline("*強調* 和 ~~刪除~~ 和 ***又粗又斜***")), ["em", "text", "del", "text", "strong"]);
    assert.deepEqual(parseInline("my_var_name 和 snake_case_word"), [{ t: "text", v: "my_var_name 和 snake_case_word" }], "英文單字中間的底線不是斜體");
    assert.deepEqual(parseInline("a * b * c"), [{ t: "text", v: "a * b * c" }], "乘號不是斜體");
    assert.deepEqual(parseInline("\\*不是強調\\*"), [{ t: "text", v: "*不是強調*" }]);
    assert.deepEqual(parseInline("價格是 $5 和 $10"), [{ t: "text", v: "價格是 $5 和 $10" }], "金額的 $ 不能當成數學式");
    assert.deepEqual(parseInline("花了$5。").map((n) => n.t), ["text"]);
    assert.deepEqual(parseInline("$ x $ 與 $ a \\neq 0 $").filter((n) => n.t === "math").map((n) => n.v), [" x ", " a \\neq 0 "], "兩側有空白的寫法也要認得");
    assert.deepEqual(parseInline("\\(a+b\\) 與 $$c$$").filter((n) => n.t === "math").map((n) => n.v), ["a+b", "c"]);
    assert.deepEqual(parseInline("**粗體[2]**")[0], { t: "strong", c: [{ t: "text", v: "粗體" }, { t: "cite", n: 2 }] });
    assert.deepEqual(parseInline("依規定 [1]，見 [12]，[123] 不算").filter((n) => n.t === "cite").map((n) => n.n), [1, 12]);

    // ========== 串流中途：半截標記先原樣顯示，收到結尾才變格式 ==========
    assert.deepEqual(parseInline("這是**粗體還沒結"), [{ t: "text", v: "這是**粗體還沒結" }]);
    assert.deepEqual(types(parseInline("這是**粗體結束了**")), ["text", "strong"]);
    assert.deepEqual(parseMarkdown("$$\nx = 1")[0], { type: "math", text: "x = 1" });

    // ========== 安全：連結與圖片不能變成可以點的東西，HTML 一律是文字 ==========
    const link = parseInline("[官網](https://example.com/a)")[0];
    assert.deepEqual([link.t, link.url, plain(link.c)], ["link", "https://example.com/a", "官網"]);
    assert.deepEqual(parseInline("[壞連結](javascript:alert(1))"), [{ t: "text", v: "[壞連結](javascript:alert(1))" }], "javascript: 不當成連結");
    assert.deepEqual(parseInline("![圖](http://x/y.png)"), [{ t: "text", v: "圖" }], "圖片只留說明文字");
    assert.deepEqual(parseInline("<img src=x onerror=alert(1)>"), [{ t: "text", v: "<img src=x onerror=alert(1)>" }]);
    assert.deepEqual(parseMarkdown("<script>alert(1)</script>")[0].inline, [{ t: "text", v: "<script>alert(1)</script>" }]);
    const json = JSON.stringify(parseMarkdown("<b>x</b> [a](https://e.com) ![i](http://e.com/i.png)"));
    assert.ok(!json.includes('"html"') && !json.includes('"image"'), "剖析結果裡沒有 HTML 或圖片這種節點");

    // ========== 數學式整理成好讀的文字 ==========
    assert.equal(prettyMath("x = \\frac{-b \\pm \\sqrt{b^2 - 4ac}}{2a}"), "x = (-b ± √(b² - 4ac))/(2a)");
    assert.equal(prettyMath("a \\neq 0"), "a ≠ 0");
    assert.equal(prettyMath("x^2 + 5x_1 \\leq 10^{3}"), "x² + 5x₁ ≤ 10³");
    assert.equal(prettyMath("\\text{面積} = \\pi r^2"), "面積 = π r²");
    assert.equal(prettyMath("a \\\\ b"), "a\nb", "\\\\ 變成換行");
    assert.equal(prettyMath("\\unknowncommand{x}"), "\\unknowncommand(x)", "不認得的指令保留，內容不能和指令名稱黏在一起");
    assert.equal(prettyMath("e^{-x} + x_{ij}"), "e^(-x) + x_ij");

    // ========== 效能：很長又滿是標記符號的文字不能卡住畫面 ==========
    const nasty = ("*a _b $c [d `e ~~f **g\n").repeat(1000);
    const started = Date.now();
    parseMarkdown(nasty);
    assert.ok(Date.now() - started < 2000, `剖析 ${nasty.length} 字花了 ${Date.now() - started} 毫秒`);
    const big = ("段落 **粗體** 與 $x^2$ 和 [1]。\n\n- 項目一\n- 項目二\n\n").repeat(500);
    const started2 = Date.now();
    assert.equal(parseMarkdown(big).length, 1000, "500 組「一段文字＋一個清單」");
    assert.ok(Date.now() - started2 < 1000, `剖析 ${big.length} 字花了 ${Date.now() - started2} 毫秒`);

    console.log("markdown checks passed");
    """
)


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node.js 才能執行前端純函式的檢查")
def test_markdown_parser_and_math_cleanup_work_when_actually_executed():
    with tempfile.TemporaryDirectory() as folder:
        for name in ("markdown", "math"):
            shutil.copy(WIDGET / f"{name}.js", Path(folder) / f"{name}.mjs")
        script = Path(folder) / "checks.mjs"
        script.write_text(NODE_CHECKS, encoding="utf-8")
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "markdown checks passed" in result.stdout


def test_markdown_modules_have_no_dependency_on_the_dom():
    """剖析器與數學式整理必須是純函式（才能在 Node 測試）；只有 md-dom.js 可以碰 DOM。"""
    for name in ("markdown", "math"):
        text = (WIDGET / f"{name}.js").read_text(encoding="utf-8")
        assert "document" not in text and "import " not in text, f"{name}.js 不能依賴 DOM 或其他模組"
