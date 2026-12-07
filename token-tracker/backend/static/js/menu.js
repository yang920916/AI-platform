import { h } from "./dom.js";

// 「更多」選單：用原生的 <details>，不需要額外的腳本就能開關；點選單外面或按 Esc 會收起來。
export function menu(label, items) {
  const details = h("details", { class: "menu" });
  const list = h("div", { class: "menu-list", role: "menu" });
  for (const item of items) {
    list.append(h("button", {
      class: `menu-item${item.danger ? " danger" : ""}`, type: "button", role: "menuitem",
      onclick: () => { details.removeAttribute("open"); item.onclick(); },
    }, item.label));
  }
  details.append(h("summary", { class: "btn small" }, label), list);
  return details;
}

export function installMenuClose() {
  const closeAll = (except) => document.querySelectorAll("details.menu[open]").forEach((el) => { if (!except || !el.contains(except)) el.removeAttribute("open"); });
  document.addEventListener("click", (event) => closeAll(event.target));
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeAll(null); });
}
