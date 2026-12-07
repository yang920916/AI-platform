// 複製文字到剪貼簿。
//
// 內網的系統常常是 http://（不是 https://）：瀏覽器只在 HTTPS 或 localhost 才提供 navigator.clipboard，
// 其他網址上它根本不存在，直接呼叫會失敗。所以分三層：
//   1. 標準做法 navigator.clipboard（HTTPS／localhost）；
//   2. 退回「選取文字＋execCommand('copy')」，http 也能用；
//   3. 都不行就把文字選起來，請使用者自己按複製鍵。

export async function copyViaClipboardApi(text) {
  if (!window.isSecureContext || !navigator.clipboard || !navigator.clipboard.writeText) return false;
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_error) {
    return false;
  }
}

// 暫時放一個看不見的文字框、選取後執行複製。文字框要放在對話框「裡面」：對話框開著時，
// 它外面的整個頁面都是不可操作的，放在外面會選不到。
export function copyViaSelection(text, container) {
  const previousFocus = document.activeElement;
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.setAttribute("aria-hidden", "true");
  area.style.position = "fixed";
  area.style.top = "0";
  area.style.left = "0";
  area.style.opacity = "0";
  (container || document.body).append(area);
  let copied = false;
  try {
    area.focus();
    area.select();
    area.setSelectionRange(0, text.length);
    copied = document.execCommand("copy");
  } catch (_error) {
    copied = false;
  }
  area.remove();
  if (previousFocus && typeof previousFocus.focus === "function") previousFocus.focus();
  return copied;
}

export function selectElementText(element) {
  const range = document.createRange();
  range.selectNodeContents(element);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
}

// 回傳 "copied"（已複製）或 "selected"（沒辦法自動複製，已把文字選起來讓使用者按 ⌘C／Ctrl+C）。
export async function copyText(text, element) {
  if (await copyViaClipboardApi(text)) return "copied";
  if (copyViaSelection(text, element.closest("dialog") || document.body)) return "copied";
  selectElementText(element);
  return "selected";
}
