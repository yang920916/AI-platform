// 把 markdown.js 剖析出來的節點變成 DOM。每個字都用文字節點放進去，永遠不解析 HTML。
import { h } from "./dom.js";
import { parseMarkdown } from "./markdown.js";
import { prettyMath } from "./math.js";

function inlineNodes(nodes, cite) {
  const out = [];
  for (const node of nodes) {
    switch (node.t) {
      case "text": out.push(node.v); break;
      case "br": out.push(h("br")); break;
      case "strong": out.push(h("strong", {}, inlineNodes(node.c, cite))); break;
      case "em": out.push(h("em", {}, inlineNodes(node.c, cite))); break;
      case "del": out.push(h("s", {}, inlineNodes(node.c, cite))); break;
      case "code": out.push(h("code", { class: "md-code-inline" }, node.v)); break;
      case "math": out.push(h("span", { class: "md-math-inline" }, prettyMath(node.v))); break;
      case "cite": out.push(cite ? cite(node.n) : `[${node.n}]`); break;
      // 連結不可點：只把網址印在文字後面，讓使用者自己判斷要不要複製去開。
      case "link": out.push(h("span", { class: "md-link" }, inlineNodes(node.c, cite), h("span", { class: "md-url" }, ` (${node.url})`))); break;
      default: break;
    }
  }
  return out;
}

function blockNodes(blocks, cite) {
  const out = [];
  for (const block of blocks) {
    switch (block.type) {
      case "paragraph": out.push(h("p", { class: "md-p" }, inlineNodes(block.inline, cite))); break;
      case "heading": out.push(h(`h${Math.min(6, block.level + 2)}`, { class: "md-h" }, inlineNodes(block.inline, cite))); break;
      case "code": out.push(h("pre", { class: "md-code" }, h("code", {}, block.text))); break;
      case "math": out.push(h("div", { class: "md-math" }, prettyMath(block.text))); break;
      case "hr": out.push(h("hr", { class: "md-hr" })); break;
      case "quote": out.push(h("blockquote", { class: "md-quote" }, blockNodes(block.blocks, cite))); break;
      case "list": out.push(listNode(block, cite)); break;
      case "table": out.push(tableNode(block, cite)); break;
      default: break;
    }
  }
  return out;
}

function listNode(list, cite) {
  const items = list.items.map((item) => h("li", {}, inlineNodes(item.inline, cite), item.children.map((child) => listNode(child, cite))));
  return list.ordered
    ? h("ol", { class: "md-list", start: list.start !== 1 ? list.start : null }, items)
    : h("ul", { class: "md-list" }, items);
}

function tableNode(table, cite) {
  const cell = (tag, nodes, column) => h(tag, { class: table.align[column] ? `align-${table.align[column]}` : null }, inlineNodes(nodes, cite));
  return h("div", { class: "md-table-wrap" }, h("table", { class: "md-table" },
    h("thead", {}, h("tr", {}, table.head.map((nodes, column) => cell("th", nodes, column)))),
    h("tbody", {}, table.rows.map((row) => h("tr", {}, row.map((nodes, column) => cell("td", nodes, column)))))));
}

// 把 Markdown 文字畫進容器。cite(n) 回傳「第 n 個出處」的標籤節點（沒有就印原樣 [n]）。
export function renderMarkdown(target, text, { cite = null } = {}) {
  target.replaceChildren(...blockNodes(parseMarkdown(text), cite));
}
