// 純函式：回答怎麼切塊、出處標記、處理進度與時間的文字。不碰 DOM，可以直接用 Node 測試。

// 要與 backend/config.py 的 SUPPLEMENT_MARKER 完全相同：模型在「資料只涵蓋一部分」時，會在這一行之後才補常識。
export const SUPPLEMENT_MARKER = "【一般常識補充（未經公司資料確認）】";

// 回答的四種樣子（企劃書 3.2）加上「部分」。tone 決定顏色：ok 綠、warn 琥珀、bad 紅；icon 是 icons.js 裡的圖示名稱。
export const STATES = {
  grounded: { label: "依公司知識庫回答", tone: "ok", icon: "checkCircle" },
  partial: { label: "公司知識庫＋一般常識補充", tone: "warn", icon: "layers" },
  general: { label: "知識庫沒有相關資料", tone: "warn", icon: "info" },
  not_found: { label: "知識庫查不到", tone: "warn", icon: "search" },
  unavailable: { label: "知識庫暫時用不了", tone: "bad", icon: "alert" },
};

// 整則回答都不是公司資料（知識庫沒有或用不了時，模型只能用常識）。
export function isWholeSupplement(state) {
  return state === "general" || state === "unavailable";
}

// 把回答切成「公司知識庫」與「一般常識補充」兩塊。
// streaming：串流中標記可能只到一半（例如剛收到「【一般常」），先不要把那半截字顯示在回答裡。
export function splitAnswer(text, state = "", { streaming = false } = {}) {
  if (isWholeSupplement(state)) return { main: "", supplement: text.trim() };
  const index = text.indexOf(SUPPLEMENT_MARKER);
  if (index < 0) {
    if (streaming) {
      for (let size = Math.min(SUPPLEMENT_MARKER.length - 1, text.length); size > 0; size -= 1) {
        if (text.endsWith(SUPPLEMENT_MARKER.slice(0, size))) return { main: text.slice(0, -size), supplement: "" };
      }
    }
    return { main: text, supplement: "" };
  }
  return {
    main: text.slice(0, index).trimEnd(),
    supplement: text.slice(index + SUPPLEMENT_MARKER.length).replace(/^\s+/, ""),
  };
}

// 哪些出處是回答真的引用到的：只看「公司知識庫」那一塊的 [n]（常識補充不會引用）。
// 回答完全沒標引用（模型忘了標），或全部都引用了：維持全部列出，不把任何出處藏起來。
export function groupSources(sources, companyText) {
  const cited = new Set(Array.from(String(companyText || "").matchAll(/\[(\d{1,2})\]/g), (match) => Number(match[1])));
  const used = sources.filter((source) => cited.has(source.n));
  if (used.length === 0 || used.length === sources.length) return { shown: sources, others: [] };
  return { shown: used, others: sources.filter((source) => !cited.has(source.n)) };
}

// 側欄的隱私說明：三句各自一行（誰看得到、保留多久、刪除後的備份），比一整段字好掃讀。缺的句子就不列。
export function privacyLines(status) {
  const s = status || {};
  const retention = Number(s.retention_days) > 0 ? `對話保留 ${Number(s.retention_days)} 天後自動刪除。` : "";
  return [s.privacy_notice, retention, s.backup_notice].filter((line) => typeof line === "string" && line.trim()).map((line) => line.trim());
}

export function formatMs(ms) {
  const value = Math.max(0, Number(ms) || 0);
  return value < 1000 ? `${Math.round(value)} 毫秒` : `${(value / 1000).toFixed(1)} 秒`;
}

// 回饋：再按一次同一顆就是收回（null），按另一顆就是改成另一個評價。
export function nextFeedback(current, clicked) {
  return current === clicked ? null : clicked;
}

// 處理進度：每個步驟只留最新的一筆事件，依固定順序列出。
const STEP_ORDER = ["queue", "understand", "retrieve", "generate", "check"];

export function foldProgress(events) {
  const latest = new Map();
  for (const event of events || []) {
    if (!event || event.step === undefined) continue;
    latest.set(event.step, event);
  }
  return STEP_ORDER.filter((step) => latest.has(step)).map((step) => {
    const event = latest.get(step);
    const done = event.status === "done";
    let label;
    // 排隊（我們自己的深入思考名額、或運算中心被會議分析之類占住）才會有這一步：說明在排隊、輪到會自動開始，不報還有幾位。
    if (step === "queue") label = done ? "輪到了，開始處理" : "排隊中，輪到時會自動開始處理…";
    // 深入模式的自我檢查：結果只是提醒，所以寫「找不到依據」，不寫「錯誤」。
    else if (step === "check") label = !done ? "自我檢查" : event.skipped ? "自我檢查：略過" : event.flagged > 0 ? `自我檢查：${event.flagged} 句找不到依據` : "自我檢查：每句都有依據";
    else if (step === "understand") label = "理解問題" + (done && event.rewritten ? "（已結合前文）" : "");
    else if (step === "retrieve") {
      label = "查詢知識庫";
      if (done) label += event.failed ? "：沒有查到（連線失敗）" : `：找到 ${event.found ?? 0} 筆依據${event.fallback ? "（改用原本的問法查到）" : ""}`;
    } else label = event.deep ? "深入思考並產生回答" : "產生回答";
    return { step, label, done, ms: done && event.ms !== undefined ? event.ms : null };
  });
}

// Postgres 轉成字串的時間（"2026-11-24 13:04:11.123456+00:00"）Safari 不認得，先整理成標準格式。
export function parseTime(value) {
  if (!value) return null;
  const normalized = String(value).replace(" ", "T").replace(/(\.\d{3})\d+/, "$1").replace(/\+00:00$/, "Z");
  const date = new Date(normalized);
  return Number.isNaN(date.getTime()) ? null : date;
}

// 歷史對話依日期分組：今天、昨天、過去 7 天、更早（組內維持原本的順序，也就是新的在前）。沒有項目的組不出現。
export function groupByDay(conversations, now = new Date()) {
  const startOfDay = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const today = startOfDay(now);
  const DAY = 86400000;
  const groups = [
    { label: "今天", items: [] }, { label: "昨天", items: [] }, { label: "過去 7 天", items: [] }, { label: "更早", items: [] },
  ];
  for (const item of conversations || []) {
    const date = parseTime(item.updated_at);
    const age = date ? Math.round((today - startOfDay(date)) / DAY) : Infinity;
    const index = age <= 0 ? 0 : age === 1 ? 1 : age <= 7 ? 2 : 3;
    groups[index].items.push(item);
  }
  return groups.filter((group) => group.items.length > 0);
}

// 清單上的時間：今天只顯示時間，其他天顯示月／日。
export function shortTime(value, now = new Date()) {
  const date = parseTime(value);
  if (!date) return "";
  const two = (n) => String(n).padStart(2, "0");
  const sameDay = date.toDateString() === now.toDateString();
  return sameDay ? `${two(date.getHours())}:${two(date.getMinutes())}` : `${date.getMonth() + 1}/${date.getDate()}`;
}

// ---------- 按鈕（CTA）與「把這題送給管理部」 ----------

// 按鈕的去處：只接受站內路徑（/ 開頭）或 http(s) 網址（伺服器也驗過一次）；網址裡的 {host} 換成員工現在連線用的主機名稱，
// 這樣同一顆按鈕不管員工是用網域還是 IP 連進來都去得到（各系統的 port 寫在網址裡）。不安全的一律回 null，畫面就不顯示這顆按鈕。
export function actionHref(url, hostname = "") {
  const value = String(url || "").trim();
  if (!value || /[\s\x00-\x1f]/.test(value) || value.startsWith("//") || value.startsWith("/\\")) return null;
  if (value.startsWith("/")) return value;
  const filled = hostname ? value.replace(/\{host\}/gi, hostname) : value;
  return /^https?:\/\/[^/\s{}]+/i.test(filled) ? filled : null;
}

// 只有知識庫查不到的回答（general＝用常識補充、not_found＝只回報查不到），而且已經存下來（有 id）才出現「把這題送給管理部」。
export const SUBMIT_STATES = ["general", "not_found"];

export function canSubmit(state, messageId, hasAnswer = true) {
  return SUBMIT_STATES.includes(state) && typeof messageId === "string" && messageId.length > 0 && Boolean(hasAnswer);
}

// 回答下方「送給管理部」那一列要顯示什麼。submission：null（還沒送過）、{status: "sent", sent_at}、{status: "failed"}。
export function submitView(submission, now = new Date()) {
  if (submission && submission.status === "sent") {
    return { kind: "sent", text: `已送給管理部${submission.sent_at ? `（${shortTime(submission.sent_at, now)}）` : ""}`, button: "" };
  }
  if (submission && submission.status === "failed") {
    return { kind: "retry", text: "上次沒有送成。", button: "再送一次" };
  }
  return { kind: "ask", text: "這題知識庫裡沒有。可以把它交給管理部，補進知識庫。", button: "把這題送給管理部" };
}

// ---------- 建議問題與查看原文（V1-S6） ----------

export const OPENING_MAX = 4;
export const TYPEAHEAD_MAX = 3;
export const FOLLOWUP_MAX = 3;
// 輸入到這麼多字、而且停下來這麼久，才去查有沒有相近的建議問題（不干擾輸入、也不每打一個字就查一次）。
export const TYPEAHEAD_MIN_CHARS = 2;
export const TYPEAHEAD_DELAY_MS = 350;

// 伺服器給的建議問題清單整理成畫面能直接用的：只收有編號與問題文字的，同樣的問題只留一個，最多 max 個。
export function cleanSuggestions(list, max = OPENING_MAX) {
  const out = [];
  const seen = new Set();
  for (const item of Array.isArray(list) ? list : []) {
    const id = item && typeof item.id === "string" ? item.id : "";
    const question = item && typeof item.question === "string" ? item.question.trim() : "";
    if (!id || !question || seen.has(question)) continue;
    seen.add(question);
    out.push({ id, question });
    if (out.length >= max) break;
  }
  return out;
}

// 輸入的字夠多才預測。
export function shouldPredict(text) {
  return String(text || "").trim().length >= TYPEAHEAD_MIN_CHARS;
}

// 出處卡片有沒有「查看原文」：要有知識庫編號與文件編號（舊的歷史回答存的出處沒有，就不顯示）。
export function canOpenSource(source) {
  return Boolean(source && typeof source.collection_id === "string" && source.collection_id
    && typeof source.external_ref === "string" && source.external_ref);
}

export function sourceDocumentPath(source) {
  return `/api/sources/document?collection_id=${encodeURIComponent(source.collection_id)}&ref=${encodeURIComponent(source.external_ref)}`;
}

// 文件太長只顯示前面一段時，要明講被截短了、全文多長。
export function sourceNote(data) {
  if (!data || !data.truncated) return "";
  const total = Number(data.total_chars) || 0;
  const shown = typeof data.content === "string" ? data.content.length : 0;
  return `文件很長，這裡只顯示前 ${shown.toLocaleString("en-US")} 字${total ? `（全文共 ${total.toLocaleString("en-US")} 字）` : ""}。`;
}

// ---------- 對話改名（V4-S2） ----------

export const TITLE_MAX = 60;

// 跟伺服器同一套規則：看不見的控制字元當空白、連續空白合成一個、前後空白去掉。
export function cleanTitle(text) {
  const printable = Array.from(String(text ?? "")).map((ch) => (/[\u0000-\u001f\u007f-\u009f]/.test(ch) ? " " : ch)).join("");
  return printable.split(/\s+/).filter(Boolean).join(" ");
}

// 要不要儲存：清理後是空的、或跟原本一樣就不存（回 null，名稱維持不變）；太長的截到上限（輸入框本來就限制了，這是最後一道）。
export function titleToSave(input, current) {
  const next = Array.from(cleanTitle(input)).slice(0, TITLE_MAX).join("").trim();
  return next && next !== String(current ?? "") ? next : null;
}
