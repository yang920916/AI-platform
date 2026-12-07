// 歷史對話改名的輸入列（工具間助理 V4-S2）：整列換成一個輸入框。
// Enter 或點別處＝儲存，Esc＝取消；中文輸入法選字時的 Enter 只是選字，不算儲存。
// 儲存與取消只會有一個發生、而且只一次（Enter 之後畫面重畫、輸入框被移走時還會再觸發一次 blur）。
import { h } from "./dom.js";
import { TITLE_MAX } from "./format.js";

export function renameRow(title, { onSave, onCancel }) {
  let finished = false;
  const finish = (save) => {
    if (finished) return;
    finished = true;
    if (save) onSave(input.value);
    else onCancel();
  };
  const input = h("input", { class: "convo-input", type: "text", value: title || "", maxlength: TITLE_MAX, "aria-label": "對話名稱" });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      if (event.isComposing || event.keyCode === 229) return; // 中文輸入法選字的 Enter，不是儲存
      event.preventDefault();
      finish(true);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation(); // 不要同時縮小外面的浮動視窗或關掉側欄
      finish(false);
    }
  });
  input.addEventListener("blur", () => finish(true));
  return { el: h("div", { class: "convo editing" }, input), input };
}
