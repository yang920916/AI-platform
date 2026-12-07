// 「查看原文」視窗（工具間助理 V1-S6-11）：讀整份來源文件（伺服器依你的權限向知識庫要，沒有權限或不存在一律說找不到）。
// 文件內容只轉給你、不存起來；用 Markdown 畫（每個字都是文字節點，不解析 HTML）。Esc、按空白處、關閉鈕都能關。
import { ApiError, api } from "./api.js";
import { h } from "./dom.js";
import { sourceDocumentPath, sourceNote } from "./format.js";
import { icon } from "./icons.js";
import { renderMarkdown } from "./md-dom.js";

const TITLE_ID = "source-title";

export function openSourceDialog(source) {
  const opener = document.activeElement;
  const where = [source.collection_key, ...(source.folder_path || [])].filter(Boolean).join(" / ");
  const body = h("div", { class: "dlg-body doc-body" }, h("p", { class: "dlg-note", role: "status" }, "讀取中…"));
  const closeButton = h("button", { class: "dlg-x", type: "button", "aria-label": "關閉", title: "關閉", onclick: () => close() }, icon("x", 18));
  const title = h("h2", { id: TITLE_ID }, source.title || "原文");
  const dialog = h("div", { class: "dlg doc-dlg", role: "dialog", "aria-modal": "true", "aria-labelledby": TITLE_ID, tabindex: "-1" },
    h("div", { class: "dlg-head" }, h("div", { class: "doc-head" }, title, where ? h("span", { class: "doc-where" }, where) : null), closeButton),
    body,
    h("div", { class: "dlg-foot" }, h("button", { class: "btn small", type: "button", onclick: () => close() }, "關閉")));
  const overlay = h("div", { class: "dlg-scrim" }, dialog);
  let finished = false;

  function close() {
    if (finished) return;
    finished = true;
    overlay.remove();
    document.removeEventListener("keydown", onKey, true);
    if (opener && typeof opener.focus === "function") opener.focus();
  }

  function onKey(event) {
    if (event.key === "Escape") {
      event.stopPropagation(); // 不要讓 Esc 同時縮小外面的浮動視窗
      close();
    }
  }

  overlay.addEventListener("mousedown", (event) => { if (event.target === overlay) close(); });
  document.addEventListener("keydown", onKey, true);
  document.body.append(overlay);
  dialog.focus();

  api("GET", sourceDocumentPath(source)).then((data) => {
    if (finished) return;
    if (data.title) title.textContent = data.title;
    const content = h("div", { class: "doc-text" });
    renderMarkdown(content, data.content || "");
    const note = sourceNote(data);
    body.replaceChildren(content);
    // 注意：Element.replaceChildren／append 收到 null 會寫出文字「null」，所以沒有提示就不要傳進去。
    if (note) body.append(h("p", { class: "dlg-note", role: "status" }, note));
  }).catch((error) => {
    if (finished) return;
    const text = error instanceof ApiError && error.status === 404
      ? "找不到這份文件，或你沒有權限查看。"
      : error instanceof ApiError ? error.message : "現在連不上助理，請稍後再試。";
    body.replaceChildren(h("p", { class: "dlg-note bad", role: "alert" }, text));
  });
}
