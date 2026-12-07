import { h, clear } from "./dom.js";

const dialog = () => document.getElementById("dialog");

export function closeDialog() {
  const el = dialog();
  if (el.open) el.close();
  clear(el);
}

// 右上角的 ×：永遠在原位（內容很長、對話框內捲動時也不會跑掉）。按它等於按 Esc：先送出 cancel 事件，
// 讓「確認／輸入」對話框把等待中的結果當成取消，再關閉。
function closeButton() {
  return h("button", {
    class: "dialog-close", type: "button", "aria-label": "關閉", title: "關閉",
    onclick: () => {
      if (dialog().dispatchEvent(new Event("cancel", { cancelable: true }))) closeDialog();
    },
  }, "×");
}

export function showDialog(...children) {
  const el = dialog();
  clear(el);
  el.append(h("div", { class: "dialog-body" }, ...children), closeButton());
  if (!el.open) el.showModal();
  return el;
}

// 確認對話框。options.input 有值時多一個文字欄位（例如停用原因），回傳 {ok, value}；否則回傳 boolean。
export function confirmDialog({ title, message, confirmLabel = "確定", danger = false, input = null }) {
  return new Promise((resolve) => {
    const field = input ? h("input", { type: "text", maxlength: input.maxlength || 100, placeholder: input.placeholder || "" }) : null;
    const finish = (ok) => {
      const value = field ? field.value.trim() : "";
      closeDialog();
      resolve(input ? { ok, value } : ok);
    };
    showDialog(
      h("h2", {}, title),
      h("p", {}, message),
      input ? h("div", { class: "field" }, h("label", {}, input.label), field) : null,
      h("div", { class: "dialog-actions" },
        h("button", { class: "btn", type: "button", onclick: () => finish(false) }, "取消"),
        h("button", { class: `btn ${danger ? "danger" : "primary"}`, type: "button", onclick: () => finish(true) }, confirmLabel)),
    );
    dialog().addEventListener("cancel", () => resolve(input ? { ok: false, value: "" } : false), { once: true });
    if (field) field.focus();
  });
}

export function promptName({ title, label, value = "", confirmLabel = "儲存" }) {
  return new Promise((resolve) => {
    const field = h("input", { type: "text", maxlength: 40, value });
    const finish = (result) => {
      closeDialog();
      resolve(result);
    };
    const form = h("form", { class: "dialog-body-form", onsubmit: (event) => { event.preventDefault(); finish(field.value.trim()); } },
      h("div", { class: "field" }, h("label", {}, label), field),
      h("div", { class: "dialog-actions" },
        h("button", { class: "btn", type: "button", onclick: () => finish(null) }, "取消"),
        h("button", { class: "btn primary", type: "submit" }, confirmLabel)));
    showDialog(h("h2", {}, title), form);
    dialog().addEventListener("cancel", () => resolve(null), { once: true });
    field.focus();
    field.select();
  });
}
