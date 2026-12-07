// 小型 Markdown 剖析器：只做聊天回答會用到的部分。純函式、不碰 DOM，輸出結構化節點（由 md-dom.js 轉成畫面）。
//
// 支援：標題、段落、粗體／斜體／刪除線、行內程式碼與程式碼區塊、清單（含巢狀、有序）、引用、表格、分隔線、
//       數學式（$…$、$$…$$、\(…\)、\[…\]，只整理成好讀的文字，不做排版）、出處標記 [1]。
// 刻意不做：
//   * 原始 HTML：一律當文字顯示。
//   * 可以點的連結與圖片：模型寫出來（或知識庫文件裡夾帶）的網址不能變成可信的入口，連結只把網址印出來。
// 串流中途的半截標記（例如還沒收到結尾的 **）會先照原樣顯示，等收到結尾就變成粗體。

const FENCE = /^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)\s*$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const HR = /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>\s?(.*)$/;
const BULLET = /^(\s*)[-*+]\s+(.*)$/;
const ORDERED = /^(\s*)(\d{1,9})[.)]\s+(.*)$/;
const TABLE_SEPARATOR = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;

const expandTabs = (text) => text.replace(/\t/g, "    ");

// ---------- 區塊 ----------

function mathStart(line) {
  const trimmed = line.trim();
  if (trimmed === "\\[") return { close: "\\]", rest: "" };
  if (trimmed.startsWith("$$")) {
    const rest = trimmed.slice(2);
    if (rest.length >= 2 && rest.endsWith("$$")) return { single: rest.slice(0, -2).trim() };
    return { close: "$$", rest: rest.trim() };
  }
  return null;
}

// 表格的一列拆成儲存格。不用 lookbehind 正規表示式：舊版 Safari 不支援，整個模組會載入失敗。
function splitRow(line) {
  let text = line.trim();
  if (text.startsWith("|")) text = text.slice(1);
  if (text.endsWith("|") && !text.endsWith("\\|")) text = text.slice(0, -1);
  const cells = [];
  let cell = "";
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === "\\" && text[i + 1] === "|") {
      cell += "|";
      i += 1;
    } else if (text[i] === "|") {
      cells.push(cell.trim());
      cell = "";
    } else cell += text[i];
  }
  cells.push(cell.trim());
  return cells;
}

function isTableStart(lines, index) {
  return lines[index].includes("|") && index + 1 < lines.length
    && lines[index + 1].includes("|") && lines[index + 1].includes("-") && TABLE_SEPARATOR.test(lines[index + 1]);
}

// 這一行會不會開啟新的區塊（用來截斷上一段文字）。
function startsBlock(lines, index) {
  const line = lines[index];
  return FENCE.test(line) || HEADING.test(line) || HR.test(line) || QUOTE.test(line) || BULLET.test(line)
    || ORDERED.test(line) || mathStart(line) !== null || isTableStart(lines, index);
}

function parseTable(lines, start) {
  const head = splitRow(lines[start]);
  const align = splitRow(lines[start + 1]).map((cell) => {
    const left = cell.startsWith(":");
    const right = cell.endsWith(":");
    return left && right ? "center" : right ? "right" : left ? "left" : "";
  });
  const rows = [];
  let index = start + 2;
  while (index < lines.length && lines[index].trim() !== "" && lines[index].includes("|")) {
    const cells = splitRow(lines[index]);
    rows.push(head.map((_cell, column) => parseInline(cells[column] ?? "")));
    index += 1;
  }
  return {
    block: { type: "table", head: head.map((cell) => parseInline(cell)), align: head.map((_cell, column) => align[column] || ""), rows },
    next: index,
  };
}

function buildList(items) {
  const root = { type: "list", ordered: items[0].ordered, start: items[0].start, items: [] };
  const stack = [{ indent: items[0].indent, list: root }];
  for (const item of items) {
    while (stack.length > 1 && item.indent < stack[stack.length - 1].indent) stack.pop();
    let top = stack[stack.length - 1];
    if (item.indent > top.indent && top.list.items.length) {
      const sub = { type: "list", ordered: item.ordered, start: item.start, items: [] };
      top.list.items[top.list.items.length - 1].children.push(sub);
      top = { indent: item.indent, list: sub };
      stack.push(top);
    }
    top.list.items.push({ inline: parseInline(item.lines.join("\n")), children: [] });
  }
  return root;
}

function parseList(lines, start) {
  const items = [];
  let index = start;
  while (index < lines.length) {
    const line = lines[index];
    if (HR.test(line)) break;
    const bullet = BULLET.exec(line);
    const ordered = bullet ? null : ORDERED.exec(line);
    if (bullet || ordered) {
      items.push({
        indent: expandTabs((bullet || ordered)[1]).length, ordered: Boolean(ordered),
        start: ordered ? Number(ordered[2]) : 1, lines: [bullet ? bullet[2] : ordered[3]],
      });
      index += 1;
      continue;
    }
    if (line.trim() === "") {
      // 空白行：下一個非空白行還是清單項目，清單就沒有結束。
      let next = index + 1;
      while (next < lines.length && lines[next].trim() === "") next += 1;
      if (next < lines.length && (BULLET.test(lines[next]) || ORDERED.test(lines[next])) && !HR.test(lines[next])) {
        index = next;
        continue;
      }
      break;
    }
    // 縮排比項目深的行，是這個項目折行的延續。
    const last = items[items.length - 1];
    if (last && expandTabs(/^\s*/.exec(line)[0]).length > last.indent) {
      last.lines.push(line.trim());
      index += 1;
      continue;
    }
    break;
  }
  return { block: buildList(items), next: index };
}

function parseBlocks(lines) {
  const blocks = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (line.trim() === "") {
      index += 1;
      continue;
    }

    const fence = FENCE.exec(line);
    if (fence) {
      const marker = fence[1];
      const body = [];
      index += 1;
      while (index < lines.length) {
        const closing = lines[index].trim();
        if (closing.startsWith(marker[0].repeat(marker.length)) && closing === marker[0].repeat(closing.length)) {
          index += 1;
          break;
        }
        body.push(lines[index]);
        index += 1;
      }
      blocks.push({ type: "code", lang: fence[2], text: body.join("\n") });
      continue;
    }

    const math = mathStart(line);
    if (math) {
      if (math.single !== undefined) {
        blocks.push({ type: "math", text: math.single });
        index += 1;
        continue;
      }
      const body = math.rest ? [math.rest] : [];
      index += 1;
      while (index < lines.length) {
        const trimmed = lines[index].trim();
        if (trimmed.endsWith(math.close)) {
          const before = trimmed.slice(0, -math.close.length).trim();
          if (before) body.push(before);
          index += 1;
          break;
        }
        body.push(lines[index]);
        index += 1;
      }
      blocks.push({ type: "math", text: body.join("\n") });
      continue;
    }

    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ type: "heading", level: heading[1].length, inline: parseInline(heading[2]) });
      index += 1;
      continue;
    }

    if (HR.test(line)) {
      blocks.push({ type: "hr" });
      index += 1;
      continue;
    }

    if (QUOTE.test(line)) {
      const inner = [];
      while (index < lines.length && QUOTE.test(lines[index])) {
        inner.push(QUOTE.exec(lines[index])[1]);
        index += 1;
      }
      blocks.push({ type: "quote", blocks: parseBlocks(inner) });
      continue;
    }

    if (isTableStart(lines, index)) {
      const { block, next } = parseTable(lines, index);
      blocks.push(block);
      index = next;
      continue;
    }

    if (BULLET.test(line) || ORDERED.test(line)) {
      const { block, next } = parseList(lines, index);
      blocks.push(block);
      index = next;
      continue;
    }

    const paragraph = [];
    while (index < lines.length && lines[index].trim() !== "" && (paragraph.length === 0 || !startsBlock(lines, index))) {
      paragraph.push(lines[index].trim());
      index += 1;
    }
    blocks.push({ type: "paragraph", inline: parseInline(paragraph.join("\n")) });
  }
  return blocks;
}

export function parseMarkdown(text) {
  return parseBlocks(String(text ?? "").replace(/\r\n?/g, "\n").split("\n"));
}

// ---------- 行內 ----------

const isSpace = (char) => char === undefined || /\s/.test(char);
const isWordChar = (char) => char !== undefined && /[A-Za-z0-9]/.test(char);

// 兩側有空白的 $ x $ 只在看起來像數學式時才算（避免把「$5 和 $10」這種金額當成數學式）。
function mathContentOk(content) {
  if (!content || content.includes("\n")) return false;
  if (content === content.trim()) return true;
  const trimmed = content.trim();
  return trimmed !== "" && (/^[A-Za-z]\d?$/.test(trimmed) || /[\\^_=<>+\-*/()]/.test(trimmed));
}

// 找強調的結尾標記。只往後看一小段：真實的粗體或斜體不會跨過幾千個字，
// 而且沒有上限的話，一大段沒結尾的 * 會讓每個 * 都掃到文末（串流時每格畫面都重新剖析）。
const CLOSING_LOOKAHEAD = 2000;

function findClosing(src, from, marker, accept) {
  const stop = Math.min(src.length, from + CLOSING_LOOKAHEAD);
  let at = src.indexOf(marker, from);
  while (at >= 0 && at < stop) {
    if (at > from && accept(at)) return at;
    at = src.indexOf(marker, at + 1);
  }
  return -1;
}

export function parseInline(src) {
  const out = [];
  let buffer = "";
  let i = 0;
  const flush = () => {
    if (buffer) out.push({ t: "text", v: buffer });
    buffer = "";
  };

  while (i < src.length) {
    const char = src[i];

    if (char === "\\") {
      if (src[i + 1] === "(") {
        const end = src.indexOf("\\)", i + 2);
        if (end > i + 2) {
          flush();
          out.push({ t: "math", v: src.slice(i + 2, end) });
          i = end + 2;
          continue;
        }
      }
      if (i + 1 < src.length && /[\\`*_{}[\]()#+\-.!$|~<>]/.test(src[i + 1])) {
        buffer += src[i + 1];
        i += 2;
        continue;
      }
    }

    if (char === "\n") {
      flush();
      out.push({ t: "br" });
      i += 1;
      continue;
    }

    if (char === "`") {
      let run = 1;
      while (src[i + run] === "`") run += 1;
      const ticks = "`".repeat(run);
      const end = src.indexOf(ticks, i + run);
      if (end > i + run) {
        flush();
        out.push({ t: "code", v: src.slice(i + run, end).replace(/^ (.*) $/, "$1") });
        i = end + run;
        continue;
      }
      buffer += ticks;
      i += run;
      continue;
    }

    if (char === "$") {
      if (src[i + 1] === "$") {
        const end = src.indexOf("$$", i + 2);
        if (end > i + 2) {
          flush();
          out.push({ t: "math", v: src.slice(i + 2, end) });
          i = end + 2;
          continue;
        }
      } else {
        const end = src.indexOf("$", i + 1);
        if (end > i + 1 && !/\d/.test(src[end + 1] ?? "") && mathContentOk(src.slice(i + 1, end))) {
          flush();
          out.push({ t: "math", v: src.slice(i + 1, end) });
          i = end + 1;
          continue;
        }
      }
      buffer += char;
      i += 1;
      continue;
    }

    if (char === "[") {
      const cite = /^\[(\d{1,2})\](?!\()/.exec(src.slice(i, i + 8));
      if (cite) {
        flush();
        out.push({ t: "cite", n: Number(cite[1]) });
        i += cite[0].length;
        continue;
      }
      const link = /^\[([^\]\n]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)/.exec(src.slice(i));
      if (link) {
        flush();
        out.push({ t: "link", c: parseInline(link[1]), url: link[2] });
        i += link[0].length;
        continue;
      }
    }

    if (char === "!" && src[i + 1] === "[") {
      const image = /^!\[([^\]\n]*)\]\([^)\s]*\)/.exec(src.slice(i));
      if (image) {
        buffer += image[1] || "（圖片）";
        i += image[0].length;
        continue;
      }
    }

    if ((char === "*" || char === "_" || char === "~") && src[i + 1] === char) {
      const tripled = char === "*" && src[i + 2] === "*";
      const marker = tripled ? "***" : char.repeat(2);
      const inner = i + marker.length;
      const leadOk = !isSpace(src[inner]) && !(char === "_" && isWordChar(src[i - 1]));
      if (leadOk && (char !== "~" || src[inner] !== "~")) {
        const end = findClosing(src, inner, marker, (at) => !isSpace(src[at - 1]) && !(char === "_" && isWordChar(src[at + marker.length])));
        if (end > 0) {
          flush();
          const content = parseInline(src.slice(inner, end));
          if (char === "~") out.push({ t: "del", c: content });
          else if (tripled) out.push({ t: "strong", c: [{ t: "em", c: content }] });
          else out.push({ t: "strong", c: content });
          i = end + marker.length;
          continue;
        }
      }
    } else if (char === "*" || char === "_") {
      const leadOk = !isSpace(src[i + 1]) && src[i + 1] !== char && !(char === "_" && isWordChar(src[i - 1]));
      if (leadOk) {
        const end = findClosing(src, i + 1, char, (at) =>
          !isSpace(src[at - 1]) && src[at + 1] !== char && src[at - 1] !== char && !(char === "_" && isWordChar(src[at + 1])));
        if (end > 0) {
          flush();
          out.push({ t: "em", c: parseInline(src.slice(i + 1, end)) });
          i = end + 1;
          continue;
        }
      }
    }

    buffer += char;
    i += 1;
  }
  flush();
  return out;
}
