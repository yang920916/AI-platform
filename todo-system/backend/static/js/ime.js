// 輸入法（注音、拼音、日文…）選字時按的 Enter 是「確定選字」，不是「送出」。
//
// 各瀏覽器的差別：Chrome／Firefox 在選字中的 keydown 會帶 isComposing=true（或 keyCode 229）；
// Safari 則是先觸發 compositionend、再觸發 Enter 的 keydown，這時 isComposing 已經是 false、keyCode 也不一定是 229，
// 只看 isComposing 會把「選字確定」誤當成「送出」。所以另外記下最近一次 compositionend 的時間：
// 緊接在它後面（幾十毫秒內）的 Enter 一律當成選字確定。
// 所有「按 Enter 送出／儲存」的地方都要用 isSubmitEnter()，不要自己判斷 event.isComposing。

const AFTER_COMPOSITION_MS = 80;
let lastCompositionEnd = -1e9;

export function noteCompositionEnd(timeStamp) {
  lastCompositionEnd = timeStamp;
}

if (typeof document !== 'undefined') {
  document.addEventListener('compositionend', (event) => noteCompositionEnd(event.timeStamp), true);
}

// 這個鍵盤事件是不是輸入法在用（選字中，或剛選完字）。
export function isImeEvent(event) {
  if (event.isComposing || event.keyCode === 229 || event.key === 'Process') return true;
  return event.timeStamp - lastCompositionEnd < AFTER_COMPOSITION_MS;
}

// 單純的 Enter（沒有 Shift／Ctrl／⌘／Alt，也不是輸入法在選字）：送出或儲存用。
export function isSubmitEnter(event) {
  return event.key === 'Enter' && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey && !isImeEvent(event);
}
